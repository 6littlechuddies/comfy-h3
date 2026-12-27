// Builds ComfyUI API-format prompts for each Studio tab.
// Every builder here is validated against a real ComfyUI's /prompt by scripts/test-graphs.ts.
import { H3_CACHE_NODE, KREA_BOOST_NODE, M, REALISM_TRIGGER, flashvsrSize, h3CacheOn, realismOn, h3ErosOn, h3Frames, h3FramesFloor, viggleFramesFloor, interpOn, rtxOn, kreaBoostOn, kreaEditV2 } from "./models";
import { fastAttnOn, speedOn } from "./speed";

/** Speed-ups → Faster attention: ComfyUI's INT8 attention (only when this ComfyUI has it); off = the model as it was */
const fastAttn = (g: G, model: Link): Link => (fastAttnOn() ? o(g.add("ModelAttentionBackend", { model, attention: "comfy kitchen attention" }, "Faster attention (Speed-ups)")) : model);

type Link = [string, number];
type Inputs = Record<string, unknown>;
export type ApiGraph = Record<string, { class_type: string; inputs: Inputs; _meta?: { title: string } }>;

/** a soft-edged cut-out: BiRefNet HR-matting at 2048 px (keeps single hair strands and see-through edges; RMBG-2.0 worked
 *  at 1024 and its edge went blocky when zoomed). On a colour (e.g. chroma green) or transparent. Same ComfyUI-RMBG pack;
 *  the model (~1 GB) downloads itself the first time. */
function matte(g: G, image: Link, background: "Alpha" | "Color" = "Alpha", color = "#222222"): string {
  return g.add("BiRefNetRMBG", { image, model: "BiRefNet-HR-matting", sensitivity: 1, mask_blur: 0, mask_offset: 0, invert_output: false,
    refine_foreground: true, unload_model: false, background, background_color: color });
}

class G {
  graph: ApiGraph = {};
  private n = 0;
  add(class_type: string, inputs: Inputs, title?: string): string {
    const id = String(++this.n);
    this.graph[id] = { class_type, inputs, ...(title ? { _meta: { title } } : {}) };
    return id;
  }
}
const o = (id: string, slot = 0): Link => [id, slot];

export interface LoraPick {
  name: string; strength: number;
  /** switched off: kept in the list but not used */
  off?: boolean;
  /** the LoRA's trigger words (from CivitAI), added to the prompt automatically unless noAuto */
  trigger?: string;
  noAuto?: boolean;
}
/** the LoRAs that are switched on */
export const activeLoras = (ls: LoraPick[]) => ls.filter((l) => !l.off && l.strength !== 0);
/** add the trigger words of the switched-on LoRAs that aren't in the prompt yet */
export function withTriggers(prompt: string, ls: LoraPick[]): string {
  // Only the trigger WORD itself (the first one in the LoRA's list, e.g. "acmc") — not the creator's whole list of
  // suggested tags. Those lists are recipes for the character's default look ("twintails, brown hair, striped armor…");
  // adding all of them dragged every picture back to that look, whatever the prompt said (a goth girl came out in
  // armour). And when your prompt already has the trigger, nothing is added: your words decide the rest.
  const low = prompt.toLowerCase();
  const add: string[] = [];
  for (const l of activeLoras(ls)) {
    if (l.noAuto || !l.trigger) continue;
    const word = l.trigger.split(/\s*[,\n]\s*/).map((x) => x.trim()).find(Boolean);
    if (!word || low.includes(word.toLowerCase()) || add.some((a) => a.toLowerCase() === word.toLowerCase())) continue;
    add.push(word);
  }
  return add.length ? `${add.join(", ")}, ${prompt}` : prompt;
}
export interface SamplerOpts { sampler: string; scheduler: string; steps: number; cfg: number; seed: number }

const ADULT_NEG = "child, children, kid, minor, underage, loli, shota, toddler, young child, school uniform, chibi";

// ---------------------------------------------------------------- Create
export type RealModel = "krea2" | "krea2raw";
export type AnimeModel = "anima" | "noob";
export interface CreateOpts extends SamplerOpts {
  style: "anime" | "realistic";
  /** realistic pictures: Krea 2 Turbo (default) or Krea 2 RAW */
  realModel?: RealModel;
  /** anime pictures: Anima (default) or NoobAI-XL */
  animeModel?: AnimeModel;
  /** Krea 2 RAW: Krea's turbo LoRA at this strength (0/undefined = off) */
  kreaTurboLora?: number;
  /** your own checkpoint instead of the official one: a diffusion-model file (Krea 2 / Anima fine-tunes) */
  unet?: string;
  /** …or a full SDXL checkpoint (Illustrious / NoobAI fine-tunes) */
  ckpt?: string;
  /** Illustrious only: look at this picture while drawing (IP-Adapter Plus), so a character sheet copies the picture */
  ref?: { image: string; weight: number; endAt?: number };
  positive: string;
  negative: string;
  loras: LoraPick[];
  width: number;
  height: number;
  count: number;
  cutout: boolean;
  prefix: string;
  /** finish bigger: enlarge the picture this much and redraw it lightly (a "hires fix") — ×1.5 turns 1024×1536 into 1536×2304 */
  hires?: { scale: number; denoise: number; steps?: number };
  /** Krea 2 depth control (the Krea 2 depth ControlNet-LoRA): the picture follows this depth map's pose and layout.
   *  estimate = the image is an ordinary picture: its depth is worked out first (Depth Anything V2 Small) */
  control?: { image: string; strength: number; estimate?: boolean };
  /** Krea 2: split this one picture across this many cards with Raylight (1 or unset = one card) */
  ray?: number;
}

export function buildCreate(p: CreateOpts): ApiGraph {
  const g = new G();
  let image: Link;
  /** decode the picture; with hires: enlarge it, then redraw it lightly at the new size for real detail */
  const decode = (model: Link, pos: Link, neg: Link, ks: string, vae: Link, hiresModel: Link = model): Link => {
    let img: Link = o(g.add("VAEDecode", { samples: o(ks), vae }));
    if (p.hires && p.hires.scale > 1.01) {
      const big = g.add("ImageScaleBy", { image: img, upscale_method: "lanczos", scale_by: p.hires.scale });
      const enc = g.add("VAEEncode", { pixels: o(big), vae });
      const ks2 = g.add("KSampler", { model: hiresModel, seed: p.seed, steps: p.hires.steps ?? p.steps, cfg: p.cfg, sampler_name: p.sampler, scheduler: p.scheduler,
        positive: pos, negative: neg, latent_image: o(enc), denoise: p.hires.denoise });
      img = o(g.add("VAEDecode", { samples: o(ks2), vae }));
    }
    return img;
  };
  const negative = [p.negative, ADULT_NEG].filter(Boolean).join(", ");
  if (p.style === "anime" && (p.animeModel ?? "anima") === "anima") {
    // Anima (2B, Cosmos-based) — same graph as ComfyUI's "Text to Image (Anima Base 1.0)" template (30 steps, CFG 4, er_sde/simple)
    const unet = g.add("UNETLoader", { unet_name: p.unet || M.anima, weight_dtype: "default" });
    const te = g.add("CLIPLoader", { clip_name: M.animaClip, type: "stable_diffusion", device: "default" });
    let model: Link = o(unet), clip: Link = o(te);
    for (const l of activeLoras(p.loras)) {
      const id = g.add("LoraLoader", { model, clip, lora_name: l.name, strength_model: l.strength, strength_clip: l.strength });
      model = o(id, 0); clip = o(id, 1);
    }
    const vae = g.add("VAELoader", { vae_name: M.kreaVae });
    const pos = g.add("CLIPTextEncode", { text: withTriggers(p.positive, p.loras), clip });
    const neg = g.add("CLIPTextEncode", { text: negative, clip });
    const lat = g.add("EmptyLatentImage", { width: p.width, height: p.height, batch_size: p.count });
    // depth control: the Control LoRA on the model, the depth map encoded at the picture's size and attached
    const free = model;
    if (p.control) {
      let ci: Link = o(g.add("LoadImage", { image: p.control.image }));
      if (p.control.estimate) {
        const da = g.add("DownloadAndLoadDepthAnythingV2Model", { model: M.depthAnything });
        ci = o(g.add("DepthAnything_V2", { da_model: o(da), images: ci }));
      }
      model = o(g.add("Krea2ControlLoRALoader", { model, lora_name: M.kreaDepth, strength: p.control.strength }));
      const enc = g.add("Krea2ControlImageEncode", { control_image: ci, vae: o(vae), resize: "match_latent_size", upscale_method: "lanczos", crop: "center",
        channel_mode: "grayscale", normalize: "per_image_minmax", invert: false, batch_mode: "independent_images", latent: o(lat) });
      model = o(g.add("Krea2ControlApply", { model, control_latent: o(enc, 0) }));
    }
    const ks = g.add("KSampler", {
      model, seed: p.seed, steps: p.steps, cfg: p.cfg, sampler_name: p.sampler, scheduler: p.scheduler,
      positive: o(pos), negative: o(neg), latent_image: o(lat), denoise: 1,
    });
    // the finish pass (bigger size) without the control: its latent is a different size than the depth map's
    image = decode(model, o(pos), o(neg), ks, o(vae), free);
  } else if (p.style === "anime") {
    const ck = g.add("CheckpointLoaderSimple", { ckpt_name: p.ckpt || M.noob });
    let model: Link = o(ck, 0), clip: Link = o(ck, 1);
    for (const l of activeLoras(p.loras)) {
      const id = g.add("LoraLoader", { model, clip, lora_name: l.name, strength_model: l.strength, strength_clip: l.strength });
      model = o(id, 0); clip = o(id, 1);
    }
    if (p.ref) {
      const ipm = g.add("IPAdapterModelLoader", { ipadapter_file: M.ipadapterSdxl });
      const cv = g.add("CLIPVisionLoader", { clip_name: M.clipVisionH });
      const img = g.add("LoadImage", { image: p.ref.image });
      model = o(g.add("IPAdapterAdvanced", { model, ipadapter: o(ipm), image: o(img), clip_vision: o(cv), weight: p.ref.weight, weight_type: "linear",
        combine_embeds: "concat", start_at: 0, end_at: p.ref.endAt ?? 0.8, embeds_scaling: "V only" }));
    }
    const pos = g.add("CLIPTextEncode", { text: withTriggers(p.positive, p.loras), clip });
    const neg = g.add("CLIPTextEncode", { text: negative, clip });
    const lat = g.add("EmptyLatentImage", { width: p.width, height: p.height, batch_size: p.count });
    const ks = g.add("KSampler", {
      model, seed: p.seed, steps: p.steps, cfg: p.cfg, sampler_name: p.sampler, scheduler: p.scheduler,
      positive: o(pos), negative: o(neg), latent_image: o(lat), denoise: 1,
    });
    image = decode(model, o(pos), o(neg), ks, o(ck, 2));
  } else {
    // Krea 2 Turbo — same graph as ComfyUI's "Text to Image (Krea-2 Turbo)" template (8 steps, CFG 1, euler/simple);
    // Krea 2 RAW — the undistilled base (28 steps, CFG 4.5), optionally with Krea's turbo LoRA for fewer steps
    const raw = p.realModel === "krea2raw";
    if ((p.ray ?? 1) > 1 && !p.control) return buildCreateKreaRay(p, raw, negative);
    const unet = g.add("UNETLoader", { unet_name: p.unet || (raw ? M.kreaRaw : M.kreaUnet), weight_dtype: "default" });
    let model: Link = o(unet);
    if (raw && p.kreaTurboLora && p.kreaTurboLora > 0) model = o(g.add("LoraLoaderModelOnly", { model, lora_name: M.kreaTurboLora, strength_model: p.kreaTurboLora }));
    for (const l of activeLoras(p.loras)) model = o(g.add("LoraLoaderModelOnly", { model, lora_name: l.name, strength_model: l.strength }));
    // Krea2T Enhancer (when installed): pictures follow the prompt more closely; 1.5 = the community workflows' setting
    if (kreaBoostOn()) model = o(g.add(KREA_BOOST_NODE, { model, enabled: true, strength: 1.5, debug: false }));
    model = fastAttn(g, model);
    const clip = g.add("CLIPLoader", { clip_name: M.kreaClip, type: "krea2", device: "default" });
    const vae = g.add("VAELoader", { vae_name: M.kreaVae });
    const pos = g.add("CLIPTextEncode", { text: withTriggers(p.positive, p.loras), clip: o(clip) });
    // at CFG 1 the negative is ignored anyway (the template zeroes it); above 1 it's encoded like the positive
    const neg = p.cfg > 1 ? g.add("CLIPTextEncode", { text: negative, clip: o(clip) }) : g.add("ConditioningZeroOut", { conditioning: o(pos) });
    const lat = g.add("EmptyLatentImage", { width: p.width, height: p.height, batch_size: p.count });
    // depth control: the Control LoRA on the model, the depth map encoded at the picture's size and attached
    const free = model;
    if (p.control) {
      let ci: Link = o(g.add("LoadImage", { image: p.control.image }));
      if (p.control.estimate) {
        const da = g.add("DownloadAndLoadDepthAnythingV2Model", { model: M.depthAnything });
        ci = o(g.add("DepthAnything_V2", { da_model: o(da), images: ci }));
      }
      model = o(g.add("Krea2ControlLoRALoader", { model, lora_name: M.kreaDepth, strength: p.control.strength }));
      const enc = g.add("Krea2ControlImageEncode", { control_image: ci, vae: o(vae), resize: "match_latent_size", upscale_method: "lanczos", crop: "center",
        channel_mode: "grayscale", normalize: "per_image_minmax", invert: false, batch_mode: "independent_images", latent: o(lat) });
      model = o(g.add("Krea2ControlApply", { model, control_latent: o(enc, 0) }));
    }
    const ks = g.add("KSampler", {
      model, seed: p.seed, steps: p.steps, cfg: p.cfg, sampler_name: p.sampler, scheduler: p.scheduler,
      positive: o(pos), negative: o(neg), latent_image: o(lat), denoise: 1,
    });
    // the finish pass (bigger size) without the control: its latent is a different size than the depth map's
    image = decode(model, o(pos), o(neg), ks, o(vae), free);
  }
  if (p.cutout) {
    const cut = matte(g, image);
    g.add("SaveImage", { images: o(cut), filename_prefix: p.prefix + "_cutout" }, "cutout");
  } else {
    g.add("SaveImage", { images: image, filename_prefix: p.prefix }, "result");
  }
  return g.graph;
}

/** shared by H3 videos and Krea 2 pictures on several cards: Raylight's workers, one per card, each step's work split
 *  between them (Ulysses sequence parallel). The model and its LoRAs load into the workers. */
function rayActors(g: G, n: number, unet: string, loras: { name: string; strength: number }[]): string {
  const init = g.add("RayInitializer", { ray_cluster_address: "local", ray_cluster_namespace: "default", GPU: n, ulysses_degree: n, ring_degree: 1,
    cfg_degree: 1, dp_degree: 1, sync_ulysses: false, clear_vram_after_sampling: true, FSDP: false, FSDP_CPU_OFFLOAD: false, XFuser_attention: "TORCH_FLASH",
    skip_comm_test: false, use_mmap: false });
  let lora: Link | undefined;
  for (const l of loras) lora = o(g.add("RayLoraLoader", { lora_name: l.name, strength_model: l.strength, ...(lora ? { prev_ray_lora: lora } : {}) }));
  return g.add("RayUNETLoader", { unet_name: unet, weight_dtype: "default", ray_actors_init: o(init), ...(lora ? { lora } : {}) });
}

/** Krea 2, one picture across every card (Raylight): same model, LoRAs, prompt and sampler as the one-card graph, and the
 *  2.5K finish redrawn across the cards too. "Follow the prompt harder" (Krea2T Enhancer) patches the model inside this
 *  ComfyUI, which Raylight's workers don't see, so it's left out here. */
function buildCreateKreaRay(p: CreateOpts, raw: boolean, negative: string): ApiGraph {
  const g = new G();
  const loras = [...(raw && p.kreaTurboLora && p.kreaTurboLora > 0 ? [{ name: M.kreaTurboLora, strength: p.kreaTurboLora }] : []), ...activeLoras(p.loras)];
  const actors = rayActors(g, p.ray!, p.unet || (raw ? M.kreaRaw : M.kreaUnet), loras);
  const clip = g.add("CLIPLoader", { clip_name: M.kreaClip, type: "krea2", device: "default" });
  const vae = g.add("VAELoader", { vae_name: M.kreaVae });
  const pos = g.add("CLIPTextEncode", { text: withTriggers(p.positive, p.loras), clip: o(clip) });
  const neg = p.cfg > 1 ? g.add("CLIPTextEncode", { text: negative, clip: o(clip) }) : g.add("ConditioningZeroOut", { conditioning: o(pos) });
  const lat = g.add("EmptyLatentImage", { width: p.width, height: p.height, batch_size: p.count });
  const sample = (latent: Link, steps: number, denoise: number, act: Link) => g.add("XFuserKSamplerAdvanced", {
    add_noise: "enable", noise_seed: p.seed, steps, cfg: p.cfg, sampler_name: p.sampler, scheduler: p.scheduler, ray_actors: act,
    positive: o(pos), negative: o(neg), latent_image: latent, start_at_step: 0, end_at_step: 10000, return_with_leftover_noise: "disable", denoise });
  const ks = sample(o(lat), p.steps, 1, o(actors));
  let img: Link = o(g.add("VAEDecode", { samples: o(ks), vae: o(vae) }));
  if (p.hires && p.hires.scale > 1.01) {
    const big = g.add("ImageScaleBy", { image: img, upscale_method: "lanczos", scale_by: p.hires.scale });
    const ks2 = sample(o(g.add("VAEEncode", { pixels: o(big), vae: o(vae) })), p.hires.steps ?? p.steps, p.hires.denoise, o(ks, 1));
    img = o(g.add("VAEDecode", { samples: o(ks2), vae: o(vae) }));
  }
  if (p.cutout) {
    const cut = matte(g, img);
    g.add("SaveImage", { images: o(cut), filename_prefix: p.prefix + "_cutout" }, "cutout");
  } else g.add("SaveImage", { images: img, filename_prefix: p.prefix }, "result");
  return g.graph;
}

/** the person in one picture on a plain background (no scenery left) — what a swap is shown as "who", so their old background
 *  can't bleed into the new picture */
export function buildPlainBackground(image: string, prefix: string, color = "#eeeeee"): ApiGraph {
  const g = new G();
  const l = g.add("LoadImage", { image });
  const cut = g.add("RMBG", {
    image: o(l), model: M.rmbg, sensitivity: 1, process_res: 1024, mask_blur: 0, mask_offset: 0,
    invert_output: false, refine_foreground: true, unload_model: false, background: "Color", background_color: color,
  });
  g.add("SaveImage", { images: o(cut), filename_prefix: prefix }, "result");
  return g.graph;
}

/** neutral #808080 grey cutout via BiRefNetRMBG scaled to 0.5 MP — exact same cutout BFS H3 Character Swap v1.1 uses,
 *  so users can preview and approve the cutout in ~3 s before launching a multi-minute video swap */
export function buildNeutralCutout(image: string, prefix: string): ApiGraph {
  const g = new G();
  const l = g.add("LoadImage", { image });
  const cut = matte(g, o(l), "Color", "#808080");
  const scaled = g.add("ImageScaleToTotalPixels", { image: o(cut), upscale_method: "lanczos", megapixels: 0.5, resolution_steps: 16 });
  g.add("SaveImage", { images: o(scaled), filename_prefix: prefix }, "result");
  return g.graph;
}

/** remove the background of one picture (transparent PNG, soft hair edges) */
export function buildCutout(image: string, prefix: string): ApiGraph {
  const g = new G();
  const l = g.add("LoadImage", { image });
  g.add("SaveImage", { images: o(matte(g, o(l))), filename_prefix: prefix }, "result");
  return g.graph;
}

/** the person on flat chroma-key green: their own pixels and lighting untouched, hair strands blended onto the green the
 *  way a real green screen shot looks — key it in Photoshop / Premiere / CapCut */
export function buildGreenScreen(image: string, prefix: string, color = "#00B140"): ApiGraph {
  const g = new G();
  const l = g.add("LoadImage", { image });
  g.add("SaveImage", { images: o(matte(g, o(l), "Color", color)), filename_prefix: prefix }, "result");
  return g.graph;
}

/** Hole-free #808080 grey cutout once per character for V9 Master Pack:
 *  - "birefnet" (default): full-body BiRefNet HR-matting on 768×1024 -> unbroken face + body proportions, zero interior holes
 *  - "face": head+hair+neck FaceSegment crop for front refs with a hand/peace-sign near the face */
export function buildMasterPackCutout(image: string, prefix: string, mode: "birefnet" | "face" = "birefnet"): ApiGraph {
  const g = new G();
  const l = g.add("LoadImage", { image });
  const sc = g.add("ImageScale", { image: o(l), upscale_method: "lanczos", width: 768, height: 1024, crop: "center" });
  if (mode === "face") {
    const cr = g.add("ImageCrop", { image: o(sc), width: 768, height: 460, x: 0, y: 0 });
    const fs = g.add("FaceSegment", {
      images: o(cr), Skin: true, Nose: true, Eyeglasses: true,
      "Left-eye": true, "Right-eye": true, "Left-eyebrow": true, "Right-eyebrow": true,
      "Left-ear": true, "Right-ear": true, Mouth: true, "Upper-lip": true, "Lower-lip": true,
      Hair: true, Earring: true, Neck: true, process_res: 768, mask_blur: 2, mask_offset: 2,
      invert_output: false, unload_model: false, background: "Color", background_color: "#808080",
    });
    g.add("SaveImage", { images: o(fs), filename_prefix: prefix }, "result");
    return g.graph;
  }
  const cut = matte(g, o(sc), "Color", "#808080");
  g.add("SaveImage", { images: o(cut), filename_prefix: prefix }, "result");
  return g.graph;
}

export interface MasterPackNudeCutoutOpts {
  /** Gen-0 clothed #808080 cutout (keeps huge untouched Gen-0 face & full curves pixel-aligned) */
  clothedCutoutImage: string;
  /** Optional description of garments/accessories to remove in place */
  stripDesc?: string;
  /** Preferred NSFW UNET (e.g. FinePorn_V_fp8 / BSS_DesireX2_INT8_ConvRot); falls back to stock Krea 2 Turbo */
  unet?: string;
  /** V6 SAM 3 pre-blank: detect clothes/gloves/shorts/choker and paint #808080 BEFORE General Edit V2 so zero cuffs or shorts survive */
  sam3Clean?: boolean;
  seed: number;
  prefix: string;
}

/** V6 1-time In-Place Nude Body #808080 Cutout (optional SAM 3 clothing/glove pre-blank -> krea2_general_edit_v2,
 *  ref_boost=1.0, 8 steps, purely positive bare-skin wording -> BiRefNet HR-matting): strips clothes/straps/gloves/shorts
 *  directly on the Gen-0 clothed cutout so face, makeup, eye color & full bust stay 100% pixel-aligned with zero wardrobe bleed. */
export function buildMasterPackNudeCutout(p: MasterPackNudeCutoutOpts): ApiGraph {
  const g = new G();
  const unet = g.add("UNETLoader", { unet_name: p.unet || M.kreaUnet, weight_dtype: "default" });
  let model: Link = o(g.add("LoraLoaderModelOnly", { model: o(unet), lora_name: M.kreaGeneralV2, strength_model: 1 }));
  model = fastAttn(g, model);
  const clip = g.add("CLIPLoader", { clip_name: M.kreaClip, type: "krea2", device: "default" });
  const vae = g.add("VAELoader", { vae_name: M.kreaVae });
  const ref = g.add("LoadImage", { image: p.clothedCutoutImage });
  const sc = g.add("ImageScaleToTotalPixels", { image: o(ref), upscale_method: "lanczos", megapixels: 1.0, resolution_steps: 16 });
  let srcImg: Link = o(sc);
  if (p.sam3Clean) {
    const sz = g.add("GetImageSize", { image: o(sc) });
    const sam = g.add("CheckpointLoaderSimple", { ckpt_name: M.sam3 });
    const txtC = g.add("CLIPTextEncode", {
      text: "clothing, top, shirt, tank top, bra, harness, straps, leather glove, arm guard, gauntlet, skirt, shorts, jeans, jacket, bodysuit, choker",
      clip: o(sam, 1),
    });
    const det = g.add("SAM3_Detect", {
      model: o(sam, 0), image: o(sc), conditioning: o(txtC), threshold: 0.25, refine_iterations: 2, individual_masks: false,
    });
    const grown = g.add("GrowMask", { mask: o(det, 0), expand: 18, tapered_corners: true });
    const grey = g.add("EmptyImage", { width: o(sz, 0), height: o(sz, 1), batch_size: 1, color: 0x808080 });
    srcImg = o(g.add("ImageCompositeMasked", {
      destination: o(sc), source: o(grey), x: 0, y: 0, resize_source: false, mask: o(grown),
    }));
  }
  const lat = g.add("VAEEncode", { pixels: srcImg, vae: o(vae) });
  const patched = g.add("Krea2EditModelPatch", {
    model, source_latent: o(lat), ref_boost: 1, ref_boost_a: 1, fit_mode: "fit",
    vae: o(vae), source_image: srcImg, target_latent: o(lat),
  });
  // Purely positive bare-skin wording (semantic deletion: never name banned gloves/straps/shorts that leak back into attention)
  const prompt =
    "Clean studio nude reference photograph of this exact adult woman keeping her exact face, natural eye color, eyebrows, " +
    "makeup, freckles, lips, expression, hairstyle, and head angle untouched, completely naked bare smooth human skin everywhere " +
    "below her chin: bare neck, bare shoulders, completely bare upper arms, bare elbows, bare forearms, bare wrists, bare hands, " +
    "full natural bare breasts with realistic nipples, toned bare midriff, bare waist, and bare curving hips against a plain " +
    "seamless neutral grey studio background, soft natural daylight.";
  const pos = g.add("Krea2EditGroundedEncode", { clip: o(clip), prompt, grounding_px: 768, system_prompt: "", image: srcImg });
  const neg = g.add("Krea2EditGroundedEncode", { clip: o(clip), prompt: "", grounding_px: 768, system_prompt: "", image: srcImg });
  const ks = g.add("KSampler", {
    model: o(patched), seed: p.seed, steps: 8, cfg: 1, sampler_name: "euler", scheduler: "simple",
    positive: o(pos), negative: o(neg), latent_image: o(lat), denoise: 1,
  });
  const dec = g.add("VAEDecode", { samples: o(ks), vae: o(vae) });
  const cut = matte(g, o(dec), "Color", "#808080");
  g.add("SaveImage", { images: o(cut), filename_prefix: p.prefix }, "result");
  return g.graph;
}

export interface MasterPackShotOpts {
  cutoutImage: string;
  instruction: string;
  seed: number;
  prefix: string;
  refBoost: number;
  /** Optional custom Krea 2 diffusion UNET checkpoint (defaults to stock Krea 2 Turbo) */
  unet?: string;
  loras?: LoraPick[];
  bodyAnchor?: string;
  nudeFraming?: boolean;
  /** V4 Pixel-Space 1.4× Lanczos body/fabric polish on the same UNET (NO Edit V2 LoRA, denoise 0.14, 4 steps -> 1160×1696) */
  /** Optional V4 pixel-space 1.4× Lanczos 4-step body/fabric polish (1160×1696, zero latent halos; supports separate refineUnet e.g. stock Krea 2 on DesireX) */
  bodyPolish?: { scale?: number; denoise?: number; steps?: number; loras?: LoraPick[]; refineUnet?: string } | false;
}

/** V9 Master Pack shot: verified 8-step Krea 2 Identity Edit V2 recipe (832×1216 canvas, 0.75 MP cutout ref,
 *  exact ref_boost 1.38–1.50 without halving, fast INT8 attention, CFG 1 euler/simple) + optional V4 pixel-space
 *  1.4× Lanczos 4-step body/fabric polish (1160×1696, zero latent halos, zero face drift). */
export function buildMasterPackShot(p: MasterPackShotOpts): ApiGraph {
  const g = new G();
  const unet = g.add("UNETLoader", { unet_name: p.unet || M.kreaUnet, weight_dtype: "default" });
  const editLora = kreaEditV2() ? M.kreaIdentityV2 : M.kreaEditLora;
  let model: Link = o(g.add("LoraLoaderModelOnly", { model: o(unet), lora_name: editLora, strength_model: 1 }));
  for (const l of activeLoras(p.loras ?? [])) {
    model = o(g.add("LoraLoaderModelOnly", { model, lora_name: l.name, strength_model: l.strength }));
  }
  model = fastAttn(g, model);
  const clip = g.add("CLIPLoader", { clip_name: M.kreaClip, type: "krea2", device: "default" });
  const vae = g.add("VAELoader", { vae_name: M.kreaVae });
  const loadRef = g.add("LoadImage", { image: p.cutoutImage });
  const blank = g.add("EmptyImage", { width: 832, height: 1216, batch_size: 1, color: 16777215 });
  const target = g.add("VAEEncode", { pixels: o(blank), vae: o(vae) });
  const subjScaled = g.add("ImageScaleToTotalPixels", { image: o(loadRef), upscale_method: "lanczos", megapixels: 0.75, resolution_steps: 16 });
  const subjLat = g.add("VAEEncode", { pixels: o(subjScaled), vae: o(vae) });
  const patched = g.add("Krea2EditModelPatch", {
    model, source_latent: o(target), ref_boost: p.refBoost, ref_boost_a: 1, fit_mode: "fit",
    vae: o(vae), source_image: o(blank), target_latent: o(target),
    source_latent_b: o(subjLat), source_image_b: o(subjScaled),
    ...(kreaEditV2() ? { ref_position: "beside (right of target)", ref_position_a: "aligned (trained)" } : {}),
  });
  const cleanInst = p.instruction.trim().replace(/^[a-z]\d+\s*[:\-]\s*/i, "");
  const bodyClause = p.bodyAnchor?.trim() || "her exact natural bust, narrow waist, and hip proportions from the reference picture";
  const wrapped = p.nudeFraming
    ? `Single full-frame candid photograph filling the entire frame edge to edge of this exact adult woman from the reference picture, keeping her exact face, natural eye color in ambient light, makeup, hair, skin tone, and natural hourglass proportions, completely naked: ${cleanInst}`
    : `Single full-frame candid photograph filling the entire frame edge to edge of this exact adult woman from the reference picture, keeping her exact face, natural eye color in ambient light, makeup, hair, skin tone, and ${bodyClause}, dressed solely in the single outfit described below worn directly against bare skin (or completely nude when described): ${cleanInst}`;
  const pos = g.add("Krea2EditGroundedEncode", { clip: o(clip), prompt: wrapped, grounding_px: 768, system_prompt: "", image: o(blank), image_b: o(subjScaled) });
  const neg = g.add("Krea2EditGroundedEncode", { clip: o(clip), prompt: "", grounding_px: 768, system_prompt: "", image: o(blank), image_b: o(subjScaled) });
  const ks = g.add("KSampler", { model: o(patched), seed: p.seed, steps: 8, cfg: 1, sampler_name: "euler", scheduler: "simple", positive: o(pos), negative: o(neg), latent_image: o(target), denoise: 1 });
  let outImg: Link = o(g.add("VAEDecode", { samples: o(ks), vae: o(vae) }));
  if (p.bodyPolish) {
    const scale = p.bodyPolish.scale ?? 1.4;
    const denoise = p.bodyPolish.denoise ?? 0.14;
    const steps = p.bodyPolish.steps ?? 4;
    const big = g.add("ImageScaleBy", { image: outImg, upscale_method: "lanczos", scale_by: scale });
    const enc2 = g.add("VAEEncode", { pixels: o(big), vae: o(vae) });
    const refineBase = p.bodyPolish.refineUnet && p.bodyPolish.refineUnet !== (p.unet || M.kreaUnet)
      ? g.add("UNETLoader", { unet_name: p.bodyPolish.refineUnet, weight_dtype: "default" })
      : unet;
    let m2: Link = o(refineBase);
    for (const l of activeLoras(p.bodyPolish.loras ?? [])) {
      m2 = o(g.add("LoraLoaderModelOnly", { model: m2, lora_name: l.name, strength_model: l.strength }));
    }
    m2 = fastAttn(g, m2);
    const refineText = `Crisp clean modern iPhone candid photograph: ${cleanInst} Accurate natural color balance, realistic dry matte skin pores, realistic fabric texture, muted ambient shadows on eyes.`;
    const pos2 = g.add("CLIPTextEncode", { text: refineText, clip: o(clip) });
    const neg2 = g.add("ConditioningZeroOut", { conditioning: o(pos2) });
    const ks2 = g.add("KSampler", {
      model: m2, seed: p.seed + 7, steps, cfg: 1, sampler_name: "euler", scheduler: "simple",
      positive: o(pos2), negative: o(neg2), latent_image: o(enc2), denoise,
    });
    outImg = o(g.add("VAEDecode", { samples: o(ks2), vae: o(vae) }));
  }
  g.add("SaveImage", { images: outImg, filename_prefix: p.prefix }, "result");
  return g.graph;
}

export interface CoverHeroOpts {
  prompt: string;
  /** Optional custom Krea 2 diffusion UNET (e.g. civitai/BSS_DesireX2_INT8_ConvRot.safetensors); defaults to Krea 2 Turbo */
  unet?: string;
  /** Optional separate UNET for Pass 2 1.4× skin/fabric refine (e.g. stock Krea 2 Turbo after DesireX Pass 1 -> 0% white sweat specks!) */
  refineUnet?: string;
  loras?: LoraPick[];
  /** Optional LoRAs for Pass 2 refine (defaults to p.loras when using the same UNET) */
  refineLoras?: LoraPick[];
  /** Pass 1 steps (default 10 for Krea 2 Turbo, 8 for DesireX) */
  steps?: number;
  width?: number;
  height?: number;
  /** Pixel-space 1.4× Lanczos 4-step refine (default true -> 1256×1880) */
  refine?: boolean;
  seed: number;
  prefix: string;
}

/** V7/V8 Cover-Art Hero T2I graph (896×1344 er_sde/beta + 1.4× Lanczos pixel-space 4-step crisp refine -> 1256×1880,
 *  fast INT8 attention, CFG 1): supports optional Krea 2 Turbo Pass-2 finish on DesireX outputs for 100% speck-free skin! */
export function buildCoverHero(p: CoverHeroOpts): ApiGraph {
  const g = new G();
  const unet = g.add("UNETLoader", { unet_name: p.unet || M.kreaUnet, weight_dtype: "default" });
  let model: Link = o(unet);
  for (const l of activeLoras(p.loras ?? [])) {
    model = o(g.add("LoraLoaderModelOnly", { model, lora_name: l.name, strength_model: l.strength }));
  }
  model = fastAttn(g, model);
  const clip = g.add("CLIPLoader", { clip_name: M.kreaClip, type: "krea2", device: "default" });
  const vae = g.add("VAELoader", { vae_name: M.kreaVae });
  const pos = g.add("CLIPTextEncode", { text: p.prompt, clip: o(clip) });
  const neg = g.add("ConditioningZeroOut", { conditioning: o(pos) });
  const lat = g.add("EmptyLatentImage", { width: p.width ?? 896, height: p.height ?? 1344, batch_size: 1 });
  const ks1 = g.add("KSampler", {
    model, seed: p.seed, steps: p.steps ?? 10, cfg: 1, sampler_name: "er_sde", scheduler: "beta",
    positive: o(pos), negative: o(neg), latent_image: o(lat), denoise: 1,
  });
  let outImg: Link = o(g.add("VAEDecode", { samples: o(ks1), vae: o(vae) }));
  if (p.refine !== false) {
    const big = g.add("ImageScaleBy", { image: outImg, upscale_method: "lanczos", scale_by: 1.4 });
    const enc2 = g.add("VAEEncode", { pixels: o(big), vae: o(vae) });
    let refineModel = model;
    if (p.refineUnet && p.refineUnet !== (p.unet || M.kreaUnet)) {
      const u2 = g.add("UNETLoader", { unet_name: p.refineUnet, weight_dtype: "default" });
      let m2: Link = o(u2);
      for (const l of activeLoras(p.refineLoras ?? [])) {
        m2 = o(g.add("LoraLoaderModelOnly", { model: m2, lora_name: l.name, strength_model: l.strength }));
      }
      refineModel = fastAttn(g, m2);
    }
    const ks2 = g.add("KSampler", {
      model: refineModel, seed: p.seed + 7, steps: 4, cfg: 1, sampler_name: "euler", scheduler: "simple",
      positive: o(pos), negative: o(neg), latent_image: o(enc2), denoise: p.refineUnet ? 0.22 : 0.24,
    });
    outImg = o(g.add("VAEDecode", { samples: o(ks2), vae: o(vae) }));
  }
  g.add("SaveImage", { images: outImg, filename_prefix: p.prefix }, "result");
  return g.graph;
}

// ---------------------------------------------------------------- Edit (Krea 2 Identity Edit; Anima / NoobAI redraw for anime)
/** which model edits: Krea 2 + the Identity Edit LoRA (plain-words edits, 2 pictures), or an anime redraw */
export type EditEngine = "krea" | "anima" | "noob";
export const EDIT_ENGINES: { value: EditEngine; label: string; group: string; maxImages: number; style: "realistic" | "anime" | "any" }[] = [
  { value: "krea", label: "Krea 2", group: "kedit", maxImages: 2, style: "realistic" },
  { value: "anima", label: "Anima", group: "anime", maxImages: 1, style: "anime" },
  { value: "noob", label: "Illustrious", group: "anime", maxImages: 1, style: "anime" },
];
export interface EditOpts extends SamplerOpts {
  /** default "krea" */
  engine?: EditEngine;
  /** Krea 2: how hard it holds on to the reference's look (1 = off, 4 = strong likeness; the creator's default) */
  refBoost?: number;
  /** Krea 2, two pictures: how hard it holds on to picture 1 (the scene/reference) — its layout, pose and framing.
   * 1 = copies them (the edit model's normal behaviour); lower lets your words change the pose and composition */
  sceneBoost?: number;
  images: string[]; // uploaded input filenames, image_1 first
  /** Krea 2: start from a blank white canvas of this size as picture 1 (the shape of the result), with `images` as the subject(s) —
   *  e.g. a landscape turnaround sheet from one portrait picture */
  blank?: { width: number; height: number };
  /** BFS swap (Alissonerdx, group "bfs"): picture 1 = the base, picture 2 = the head ("head") or the whole person ("body").
   *  The BFS LoRA takes the place of the Identity/General Edit LoRA; the body swap also loads the head LoRA for the face */
  swap?: "head" | "body";
  /** blank canvas, or a body swap: the new picture follows this pose's depth (Krea 2 depth control on the edit model — experimental) */
  control?: { image: string; strength: number; estimate?: boolean };
  /** Krea 2: redraw only this rectangle of picture 1 (cropped, worked on at full size, pasted back with soft edges) — e.g. the face */
  region?: { x: number; y: number; width: number; height: number; feather?: number };
  instruction: string;
  negative: string;
  /** (unused since Qwen was removed; kept so older callers compile) */
  enhance?: boolean;
  resolution: number;
  prefix: string;
  /** brush editing: input filename of a white-on-black mask the size of image 1; only that area changes */
  mask?: string;
  maskSoftness?: number;
  /** the mask marks what to keep (e.g. the person, for a new background): everything else changes */
  maskInvert?: boolean;
  /** brush removal: blank out the painted area (smeared to its surrounding colours) before the edit model sees the picture, so
   *  it can't copy the person or thing back from its reference — it has to paint what belongs there instead */
  fillMask?: boolean;
  /** img2img: start from image 1 itself and only change this much (0–1), e.g. for blending a composite */
  denoise?: number;
  /** LoRAs for the edit model (style, character) — their trigger words are added to the instruction */
  loras?: LoraPick[];
  /** Illustrious redraw only: look at this picture while drawing (IP-Adapter Plus), e.g. the character's own picture */
  ref?: { image: string; weight: number; endAt?: number };
  /** your own fine-tune instead of the official model: Krea 2 / Anima diffusion model, or an Illustrious checkpoint */
  unet?: string;
  ckpt?: string;
}

export function buildEdit(p: EditOpts): ApiGraph {
  const engine = p.engine ?? "krea";
  if (engine === "krea") return buildKreaEdit(p);
  return buildAnimeEdit(p, engine);
}

/** put the edited pixels back only where the mask is white, with soft edges (brush editing) */
function pasteMasked(g: G, original: string, edited: Link, mask: string, softness = 12, invert = false, grow = 4): Link {
  const size = g.add("GetImageSize", { image: o(original) });
  const scaled = g.add("ImageScale", { image: edited, upscale_method: "lanczos", width: o(size, 0), height: o(size, 1), crop: "disabled" });
  const loaded = g.add("LoadImageMask", { image: mask, channel: "red" });
  const m = invert ? g.add("InvertMask", { mask: o(loaded) }) : loaded;
  const grown = g.add("GrowMask", { mask: o(m), expand: grow, tapered_corners: true });
  const asImg = g.add("MaskToImage", { mask: o(grown) });
  const blur = g.add("ImageBlur", { image: o(asImg), blur_radius: Math.min(31, Math.max(1, Math.round(softness))), sigma: Math.min(10, Math.max(0.5, softness / 2)) });
  const soft = g.add("ImageToMask", { image: o(blur), channel: "red" });
  return o(g.add("ImageCompositeMasked", { destination: o(original), source: o(scaled), x: 0, y: 0, resize_source: false, mask: o(soft) }));
}

/** Krea 2 + Identity Edit LoRA (github.com/lbouaraba/comfyui-krea2edit): the picture goes in twice — as latent tokens
 * (its look) and through the Qwen3-VL text encoder (what's in it). Picture 1 = the one being edited (the scene),
 * picture 2 = an optional second reference (the person to put in). Same wiring as the node's example workflow. */
function buildKreaEdit(p: EditOpts): ApiGraph {
  const g = new G();
  const unet = g.add("UNETLoader", { unet_name: p.unet || M.kreaUnet, weight_dtype: "default" });
  // V2 (once downloaded): two LoRAs, one per task — Identity Edit when a person comes from a second picture (or onto a blank
  // sheet), General Edit for plain-words changes to one picture. Loading both breaks the picture, so it's one or the other.
  const v2 = kreaEditV2();
  const identity = !!p.blank || p.images.length > 1;
  const editLora = !v2 ? M.kreaEditLora : identity ? M.kreaIdentityV2 : M.kreaGeneralV2;
  // BFS swap: its own LoRA instead of the edit LoRA (as in its creator's workflow); body swap = body 0.5 + head 0.5, his starting point
  const swapLoras: [string, number][] = p.swap === "head" ? [[M.bfsHead, 1]] : p.swap === "body" ? [[M.bfsBody, 0.5], [M.bfsHead, 0.5]] : [[editLora, 1]];
  let model: Link = o(unet);
  for (const [name, w] of swapLoras) model = o(g.add("LoraLoaderModelOnly", { model, lora_name: name, strength_model: w }));
  for (const l of activeLoras(p.loras ?? [])) model = o(g.add("LoraLoaderModelOnly", { model, lora_name: l.name, strength_model: l.strength }));
  model = fastAttn(g, model);
  const clip = g.add("CLIPLoader", { clip_name: M.kreaClip, type: "krea2", device: "default" });
  const vae = g.add("VAELoader", { vae_name: M.kreaVae });
  const loads = p.images.slice(0, 2).map((f) => g.add("LoadImage", { image: f }));
  // the untouched picture 1: what the result is pasted back onto
  const orig = loads[0];
  if (p.fillMask && p.mask && loads[0]) {
    // shrink the picture to a few pixels and blow it back up = the colours around the area, with no shapes left; put that into
    // the painted area (grown a little so no outline of the old thing survives)
    const size = g.add("GetImageSize", { image: o(orig) });
    const tiny = g.add("ImageScale", { image: o(orig), upscale_method: "area", width: 24, height: 24, crop: "disabled" });
    const blob = g.add("ImageScale", { image: o(tiny), upscale_method: "bilinear", width: o(size, 0), height: o(size, 1), crop: "disabled" });
    const hole = g.add("GrowMask", { mask: o(g.add("LoadImageMask", { image: p.mask, channel: "red" })), expand: 16, tapered_corners: true });
    loads[0] = g.add("ImageCompositeMasked", { destination: o(orig), source: o(blob), x: 0, y: 0, resize_source: false, mask: o(hole) });
  }
  // output: picture 1's shape at about 1 megapixel (the LoRA's sweet spot; above 2 MP the source bleeds through)
  const mp = Math.min(2, Math.max(0.5, (p.resolution || 1024) ** 2 / 1048576));
  // blank canvas: picture 1 is plain white at the size asked for (nothing in it to bleed through), the pictures given are the subject
  const first = p.blank ? g.add("EmptyImage", { width: p.blank.width, height: p.blank.height, batch_size: 1, color: 16777215 })
    : p.region ? g.add("ImageCrop", { image: o(loads[0]), width: p.region.width, height: p.region.height, x: p.region.x, y: p.region.y }) : loads[0];
  const rest = p.blank ? loads : loads.slice(1);
  const scene = p.blank ? first : g.add("ImageScaleToTotalPixels", { image: o(first), upscale_method: "lanczos", megapixels: mp, resolution_steps: 16 });
  const target = g.add("VAEEncode", { pixels: o(scene), vae: o(vae) });
  const two = rest.length > 0;
  const subject = two ? g.add("ImageScaleToTotalPixels", { image: o(rest[0]), upscale_method: "lanczos", megapixels: p.blank ? Math.min(mp, 1.2) : mp, resolution_steps: 16 }) : null;
  const subjectLat = subject ? g.add("VAEEncode", { pixels: o(subject), vae: o(vae) }) : null;
  if (p.control && (p.blank || p.swap === "body")) {
    // a character from her sheet in a PoseWear pose: the depth steers the body position, the sheet keeps the likeness
    let ci: Link = o(g.add("LoadImage", { image: p.control.image }));
    // a swap on one person's square: the depth of that same square, so it lines up with what's redrawn
    if (p.region && !p.blank) ci = o(g.add("ImageCrop", { image: ci, width: p.region.width, height: p.region.height, x: p.region.x, y: p.region.y }));
    if (p.control.estimate) { const da = g.add("DownloadAndLoadDepthAnythingV2Model", { model: M.depthAnything }); ci = o(g.add("DepthAnything_V2", { da_model: o(da), images: ci })); }
    model = o(g.add("Krea2ControlLoRALoader", { model, lora_name: M.kreaDepth, strength: p.control.strength }));
    const enc = g.add("Krea2ControlImageEncode", { control_image: ci, vae: o(vae), resize: "match_latent_size", upscale_method: "lanczos", crop: "center", channel_mode: "grayscale", normalize: "per_image_minmax", invert: false, batch_mode: "independent_images", latent: o(target) });
    model = o(g.add("Krea2ControlApply", { model, control_latent: o(enc, 0) }));
  }
  const patched = g.add("Krea2EditModelPatch", {
    // the hold: v1.2's 4 = strong likeness; V2 Identity reaches that at about 2 (its creator's setting), V2 General stays at 4
    model, source_latent: o(target), ref_boost: v2 && identity ? Math.max(1, (p.refBoost ?? 4) / 2) : p.refBoost ?? 4, ref_boost_a: p.sceneBoost ?? 1, fit_mode: "fit",
    vae: o(vae), source_image: o(scene), target_latent: o(target),
    ...(subject && subjectLat ? { source_latent_b: o(subjectLat), source_image_b: o(subject) } : {}),
    // V2 nodes: putting a person into a scene works best with the scene pinned to the layout and the person placed beside it
    // (their look still flows, but their own pose and framing don't get copied over the scene's)
    // a blank canvas (training sets, sheets): the person beside it too, so new angles aren't pinned to their picture's own pose
    // BFS swap: its workflow's patch settings — no extra hold (1, 1, fit), the reference where the LoRA was trained to see it
    ...(p.swap ? { ref_boost: 1, ref_boost_a: 1 } : {}),
    ...(v2 && subject && !p.region && !p.swap ? { ref_position: "beside (right of target)", ref_position_a: "aligned (trained)" } : {}),
  });
  const imgs = { image: o(scene), ...(subject ? { image_b: o(subject) } : {}) };
  const pos = g.add("Krea2EditGroundedEncode", { clip: o(clip), prompt: withTriggers(p.instruction, p.loras ?? []), grounding_px: p.swap ? 512 : 768, system_prompt: "", ...imgs });
  const neg = g.add("Krea2EditGroundedEncode", { clip: o(clip), prompt: p.cfg > 1 ? p.negative : "", grounding_px: 768, system_prompt: "", ...imgs });
  // a light redraw (repaint 0.32–0.42, face pass 0.45, light blend 0.2) needs far fewer steps than a full edit: ComfyUI runs every
  // step asked for even at low denoise, so 20 steps at 0.42 cost as much as a whole edit (~2 min each on a 16 GB card)
  const partial = p.denoise != null && p.denoise < 0.6;
  const steps = partial ? Math.max(6, Math.min(p.steps, Math.ceil(p.steps * p.denoise! * 1.25))) : p.steps;
  const ks = g.add("KSampler", {
    model: o(patched), seed: p.seed, steps, cfg: p.cfg, sampler_name: p.sampler, scheduler: p.scheduler,
    positive: o(pos), negative: o(neg), latent_image: o(target), denoise: p.denoise != null && p.denoise < 1 ? p.denoise : 1,
  });
  let img = o(g.add("VAEDecode", { samples: o(ks), vae: o(vae) }));
  if (p.region) {
    // back to the crop's size, then onto the original through a soft-edged rectangle
    const r = p.region, f = r.feather ?? Math.max(8, Math.round(Math.min(r.width, r.height) * 0.12));
    const small = g.add("ImageScale", { image: img, upscale_method: "lanczos", width: r.width, height: r.height, crop: "disabled" });
    let soft: string;
    if (p.mask) {
      // painted area inside the square: only the paint changes, with soft edges (ImageBlur takes at most 31 px)
      const sm = p.maskSoftness ?? 12;
      const m = g.add("CropMask", { mask: o(g.add("LoadImageMask", { image: p.mask, channel: "red" })), x: r.x, y: r.y, width: r.width, height: r.height });
      // a removal cleared a wider patch (see fillMask): paste back at least that much, or the old thing's outline survives
      const grown = g.add("GrowMask", { mask: o(m), expand: p.fillMask ? 20 : 4, tapered_corners: true });
      const blur = g.add("ImageBlur", { image: o(g.add("MaskToImage", { mask: o(grown) })), blur_radius: Math.min(31, Math.max(1, Math.round(sm))), sigma: Math.min(10, Math.max(0.5, sm / 2)) });
      soft = g.add("ImageToMask", { image: o(blur), channel: "red" });
    } else {
      const solid = g.add("SolidMask", { value: 1, width: r.width, height: r.height });
      soft = g.add("FeatherMask", { mask: o(solid), left: f, top: f, right: f, bottom: f });
    }
    img = o(g.add("ImageCompositeMasked", { destination: o(orig), source: o(small), x: r.x, y: r.y, resize_source: false, mask: o(soft) }));
  } else if (p.mask) img = pasteMasked(g, orig, img, p.mask, p.maskSoftness, p.maskInvert, p.fillMask ? 20 : 4);
  g.add("SaveImage", { images: img, filename_prefix: p.prefix }, "result");
  return g.graph;
}

/** "Extend to wallpaper": Qwen-Image-2.1 + ausboss's Outpaint LoRA v2 (civitai.com/models/2967375), its author's recipe: the
 *  picture on a flat-gray (#808080) canvas, the canvas as image_1 of the Qwen 2.1 encoder at resolution 0, the trigger
 *  sentence (+ "Scene: …"), 25 steps, CFG 1, euler/simple, denoise 1 — no noise mask (it makes a seam on Qwen 2.1).
 *  Big extensions go in steps (each adds a strip next to real pixels, as the cloud tools do): every stage's result, with the
 *  picture put back in, is the next stage's centre. At the end it's scaled to full size and the ORIGINAL is pasted back over
 *  the middle pixel for pixel, with a thin feathered seam. */
export interface ExtendStage { w: number; h: number }
export function buildExtend(p: { image: string; full: { w: number; h: number }; work: { w: number; h: number }; stages: ExtendStage[];
  prompt: string; seed: number; prefix: string }): ApiGraph {
  const g = new G();
  let model = g.add("LoraLoaderModelOnly", { model: o(g.add("UNETLoader", { unet_name: M.qwen21, weight_dtype: "default" })), lora_name: M.qwen21Outpaint, strength_model: 1 });
  // Speed-ups → Faster Extend: Qwen Image 2.1's official turbo LoRA on top — 8 steps instead of 25 (euler/simple, CFG 1)
  const turbo = speedOn("extendTurbo");
  if (turbo) model = g.add("LoraLoaderModelOnly", { model: o(model), lora_name: M.qwen21Turbo, strength_model: 1 }, "Faster Extend (Speed-ups)");
  const clip = g.add("CLIPLoader", { clip_name: M.qwen21TE, type: "qwen_image", device: "default" });
  const vae = g.add("VAELoader", { vae_name: M.qwen21Vae });
  const orig = g.add("LoadImage", { image: p.image });
  // the picture at working size: the centre of the first canvas, and put back after every stage so it never drifts
  const small = g.add("ImageScale", { image: o(orig), upscale_method: "lanczos", width: p.work.w, height: p.work.h, crop: "disabled" });
  let prev: Link = o(small), pw = p.work.w, ph = p.work.h, ox = 0, oy = 0;
  p.stages.forEach((st, i) => {
    const x = Math.floor((st.w - pw) / 2), y = Math.floor((st.h - ph) / 2);
    const gray = g.add("EmptyImage", { width: st.w, height: st.h, batch_size: 1, color: 0x808080 });
    const canvas = g.add("ImageCompositeMasked", { destination: o(gray), source: prev, x, y, resize_source: false });
    const enc = g.add("TextEncodeQwenImage21", { clip: o(clip), prompt: p.prompt, negative_prompt: "", vae: o(vae), resolution: 0, "images.image_1": o(canvas) });
    const ks = g.add("KSampler", { model: o(model), seed: p.seed + i, steps: turbo ? 8 : 25, cfg: 1, sampler_name: "euler", scheduler: "simple",
      positive: o(enc, 0), negative: o(enc, 1), latent_image: o(enc, 2), denoise: 1 });
    const dec = g.add("VAEDecode", { samples: o(ks), vae: o(vae) });
    ox += x; oy += y;
    prev = o(g.add("ImageCompositeMasked", { destination: o(dec), source: o(small), x: ox, y: oy, resize_source: false }));
    pw = st.w; ph = st.h;
  });
  // full size, then the original itself on top (only a 32-pixel blend where it meets the new parts)
  const W = Math.round(pw * (p.full.h / p.work.h)), H = Math.round(ph * (p.full.h / p.work.h));
  const big = g.add("ImageScale", { image: prev, upscale_method: "lanczos", width: W, height: H, crop: "disabled" });
  const k = p.full.h / p.work.h, fx = Math.round(ox * k), fy = Math.round(oy * k), f = 32;
  const edge = g.add("FeatherMask", { mask: o(g.add("SolidMask", { value: 1, width: p.full.w, height: p.full.h })),
    left: fx > 0 ? f : 0, top: fy > 0 ? f : 0, right: fx + p.full.w < W ? f : 0, bottom: fy + p.full.h < H ? f : 0 });
  const img = g.add("ImageCompositeMasked", { destination: o(big), source: o(orig), x: Math.max(0, fx), y: Math.max(0, fy), resize_source: false, mask: o(edge) });
  g.add("SaveImage", { images: o(img), filename_prefix: p.prefix }, "result");
  return g.graph;
}

/** Qwen-Image-Edit-2511 (ComfyUI's official "Image Edit (Qwen-Image 2511)" template): image1 is the picture being changed,
 *  image2/image3 are references; the prompt calls them Picture 1/2/3. Best = Qwen's own settings (40 steps, CFG 4);
 *  fast = the 4-step Lightning LoRA (CFG 1). full = the bf16 model instead of fp8 (big cards). The output keeps image1's shape
 *  at about 1 MP. Used by the edit chat's "Qwen + Krea" route as the first pass. */
export function buildQwenEdit(p: { images: string[]; prompt: string; seed: number; prefix: string; fast?: boolean; full?: boolean;
  /** turn the camera with the Multiple Angles LoRA (prompt then is "<sks> back view eye-level shot wide shot") */
  angles?: boolean }): ApiGraph {
  const g = new G();
  const unet = g.add("UNETLoader", { unet_name: p.full ? M.qwenEditFull : M.qwenEdit, weight_dtype: "default" });
  let model: Link = o(g.add("CFGNorm", { model: o(g.add("ModelSamplingAuraFlow", { model: o(unet), shift: 3.1 })), strength: 1 }));
  if (p.angles) model = o(g.add("LoraLoaderModelOnly", { model, lora_name: M.qwenAngles, strength_model: 0.9 }));
  if (p.fast) model = o(g.add("LoraLoaderModelOnly", { model, lora_name: M.qwenLightning, strength_model: 1 }));
  const clip = g.add("CLIPLoader", { clip_name: M.qwenEditClip, type: "qwen_image", device: "default" });
  const vae = g.add("VAELoader", { vae_name: M.kreaVae });
  const loads = p.images.slice(0, 3).map((f) => g.add("LoadImage", { image: f }));
  const first = g.add("FluxKontextImageScale", { image: o(loads[0]) });
  const imgs: Record<string, Link> = { image1: o(first), ...(loads[1] ? { image2: o(loads[1]) } : {}), ...(loads[2] ? { image3: o(loads[2]) } : {}) };
  const enc = (text: string) => g.add("FluxKontextMultiReferenceLatentMethod", { conditioning: o(g.add("TextEncodeQwenImageEditPlus", { clip: o(clip), vae: o(vae), prompt: text, ...imgs })), reference_latents_method: "index_timestep_zero" });
  const ks = g.add("KSampler", { model, seed: p.seed, steps: p.fast ? 4 : 40, cfg: p.fast ? 1 : 4, sampler_name: "euler", scheduler: "simple",
    positive: o(enc(p.prompt)), negative: o(enc("")), latent_image: o(g.add("VAEEncode", { pixels: o(first), vae: o(vae) })), denoise: 1 });
  g.add("SaveImage", { images: o(g.add("VAEDecode", { samples: o(ks), vae: o(vae) })), filename_prefix: p.prefix }, "result");
  return g.graph;
}

/** where is it? SAM 3 finds what the words name ("face") and the boxes come back as text: [{x,y,width,height,score}, …] */
export function buildFind(image: string, what: string, threshold = 0.4): ApiGraph {
  const g = new G();
  const ck = g.add("CheckpointLoaderSimple", { ckpt_name: M.sam3 });
  const img = g.add("LoadImage", { image });
  const txt = g.add("CLIPTextEncode", { text: what, clip: o(ck, 1) });
  const det = g.add("SAM3_Detect", { model: o(ck, 0), image: o(img), conditioning: o(txt), threshold, refine_iterations: 1, individual_masks: false });
  g.add("PreviewAny", { source: o(det, 1) }, "boxes");
  return g.graph;
}

/** finishing upscale: the picture enlarged (lanczos) and lightly redrawn at the new size by the model that suits it — real
 *  new detail (skin, hair, fabric) without changing what's in it. Tiled VAE so big sizes fit. */
/** quick upscale: NVIDIA RTX Video Super Resolution on a still picture — a second or two, sharpens what's there, no redraw */
export function buildRtxUpscale(p: { image: string; scale: number; prefix: string }): ApiGraph {
  const g = new G();
  const src = g.add("LoadImage", { image: p.image });
  const up = g.add("RTXVideoSuperResolution", { images: o(src), resize_type: "scale by multiplier", "resize_type.scale": Math.min(4, Math.max(1, p.scale)),
    quality: "HIGHBITRATE_ULTRA", strength: 1, image_encoding: "8-bit RGB" });
  g.add("SaveImage", { images: o(up), filename_prefix: p.prefix }, "result");
  return g.graph;
}

export function buildUpscale(p: { image: string; engine: "krea" | "anima" | "noob"; scale: number; denoise: number; prompt: string; negative?: string;
  steps: number; cfg: number; sampler: string; scheduler: string; seed: number; unet?: string; ckpt?: string; loras?: LoraPick[]; prefix: string }): ApiGraph {
  const g = new G();
  let model: Link, clip: Link, vae: Link;
  if (p.engine === "noob") {
    const ck = g.add("CheckpointLoaderSimple", { ckpt_name: p.ckpt || M.noob });
    model = o(ck); clip = o(ck, 1); vae = o(ck, 2);
  } else {
    model = o(g.add("UNETLoader", { unet_name: p.unet || (p.engine === "anima" ? M.anima : M.kreaUnet), weight_dtype: "default" }));
    clip = o(g.add("CLIPLoader", p.engine === "anima" ? { clip_name: M.animaClip, type: "stable_diffusion", device: "default" } : { clip_name: M.kreaClip, type: "krea2", device: "default" }));
    vae = o(g.add("VAELoader", { vae_name: M.kreaVae }));
  }
  for (const l of activeLoras(p.loras ?? [])) {
    const id = g.add("LoraLoader", { model, clip, lora_name: l.name, strength_model: l.strength, strength_clip: l.strength });
    model = o(id, 0); clip = o(id, 1);
  }
  const src = g.add("LoadImage", { image: p.image });
  const big = g.add("ImageScaleBy", { image: o(src), upscale_method: "lanczos", scale_by: p.scale });
  const lat = g.add("VAEEncodeTiled", { pixels: o(big), vae, tile_size: 1024, overlap: 64, temporal_size: 64, temporal_overlap: 8 });
  const pos = g.add("CLIPTextEncode", { text: withTriggers(p.prompt, p.loras ?? []), clip });
  const neg = p.engine === "krea" && p.cfg <= 1 ? g.add("ConditioningZeroOut", { conditioning: o(pos) }) : g.add("CLIPTextEncode", { text: [p.negative, ADULT_NEG].filter(Boolean).join(", "), clip });
  const ks = g.add("KSampler", { model, seed: p.seed, steps: p.steps, cfg: p.cfg, sampler_name: p.sampler, scheduler: p.scheduler, positive: o(pos), negative: o(neg), latent_image: o(lat), denoise: p.denoise });
  const img = g.add("VAEDecodeTiled", { samples: o(ks), vae, tile_size: 1024, overlap: 64, temporal_size: 64, temporal_overlap: 8 });
  g.add("SaveImage", { images: o(img), filename_prefix: p.prefix }, "result");
  return g.graph;
}

/** "select by words": SAM 3's outline of what the words name, grown a little, saved as a white-on-black mask the size of the
 *  picture (like a painted one) — plus the boxes it found, as text */
export function buildFindMask(image: string, what: string, grow = 16, threshold = 0.35, person = false,
  /** only inside this box (one of several people SAM 3 found): W/H = the picture's size */
  within?: { x: number; y: number; width: number; height: number; W: number; H: number }): ApiGraph {
  const g = new G();
  const ck = g.add("CheckpointLoaderSimple", { ckpt_name: M.sam3 });
  const img = g.add("LoadImage", { image });
  const txt = g.add("CLIPTextEncode", { text: what, clip: o(ck, 1) });
  const det = g.add("SAM3_Detect", { model: o(ck, 0), image: o(img), conditioning: o(txt), threshold, refine_iterations: 2, individual_masks: false });
  let sel: Link = o(det, 0);
  if (person) {
    // a whole person: SAM 3 says which person (and where), RMBG draws their exact edge — hair, fingers, the gap under an
    // arm — so the background around them isn't part of what gets redrawn
    const matte = g.add("RMBG", {
      image: o(img), model: M.rmbg, sensitivity: 1, process_res: 1024, mask_blur: 0, mask_offset: 0,
      invert_output: false, refine_foreground: false, unload_model: false, background: "Alpha", background_color: "#222222",
    });
    const near = g.add("GrowMask", { mask: o(det, 0), expand: 40, tapered_corners: true });
    sel = o(g.add("MaskComposite", { destination: o(matte, 1), source: o(near), x: 0, y: 0, operation: "multiply" }));
  }
  if (within) {
    // one person of several: everything outside their box (padded a little, for hair and hands) is cut away
    const pad = Math.round(Math.max(within.width, within.height) * 0.06);
    const x = Math.max(0, Math.round(within.x - pad)), y = Math.max(0, Math.round(within.y - pad));
    const w = Math.min(within.W - x, Math.round(within.width + pad * 2)), h = Math.min(within.H - y, Math.round(within.height + pad * 2));
    const canvas = g.add("SolidMask", { value: 0, width: within.W, height: within.H });
    const rect = g.add("MaskComposite", { destination: o(canvas), source: o(g.add("SolidMask", { value: 1, width: w, height: h })), x, y, operation: "add" });
    sel = o(g.add("MaskComposite", { destination: sel, source: o(rect), x: 0, y: 0, operation: "multiply" }));
  }
  const grown = g.add("GrowMask", { mask: sel, expand: Math.max(0, Math.round(grow)), tapered_corners: true });
  // helper files live in studio/_work: kept out of the tray and the catalog
  g.add("SaveImage", { images: o(g.add("MaskToImage", { mask: o(grown) })), filename_prefix: "studio/_work/mask" }, "mask");
  g.add("PreviewAny", { source: o(det, 1) }, "boxes");
  return g.graph;
}

/** anime redraw: picture 1 is redrawn by Anima or NoobAI-XL from a description of the result, keeping as much as the
 * strength allows (img2img); with a painted area only that part is redrawn (inpaint). One picture only. */
function buildAnimeEdit(p: EditOpts, engine: "anima" | "noob"): ApiGraph {
  const g = new G();
  let model: Link, clip: Link, vae: Link;
  if (engine === "anima") {
    model = o(g.add("UNETLoader", { unet_name: p.unet || M.anima, weight_dtype: "default" }));
    clip = o(g.add("CLIPLoader", { clip_name: M.animaClip, type: "stable_diffusion", device: "default" }));
    vae = o(g.add("VAELoader", { vae_name: M.kreaVae }));
  } else {
    const ck = g.add("CheckpointLoaderSimple", { ckpt_name: p.ckpt || M.noob });
    model = o(ck, 0); clip = o(ck, 1); vae = o(ck, 2);
  }
  for (const l of activeLoras(p.loras ?? [])) {
    const id = g.add("LoraLoader", { model, clip, lora_name: l.name, strength_model: l.strength, strength_clip: l.strength });
    model = o(id, 0); clip = o(id, 1);
  }
  if (p.ref && engine === "noob") {
    const ipm = g.add("IPAdapterModelLoader", { ipadapter_file: M.ipadapterSdxl });
    const cv = g.add("CLIPVisionLoader", { clip_name: M.clipVisionH });
    const rimg = g.add("LoadImage", { image: p.ref.image });
    model = o(g.add("IPAdapterAdvanced", { model, ipadapter: o(ipm), image: o(rimg), clip_vision: o(cv), weight: p.ref.weight, weight_type: "linear",
      combine_embeds: "concat", start_at: 0, end_at: p.ref.endAt ?? 0.8, embeds_scaling: "V only" }));
  }
  const src = g.add("LoadImage", { image: p.images[0] });
  const mp = Math.min(2, Math.max(0.5, (p.resolution || 1024) ** 2 / 1048576));
  const scaled = g.add("ImageScaleToTotalPixels", { image: o(src), upscale_method: "lanczos", megapixels: mp, resolution_steps: 64 });
  let lat: Link = o(g.add("VAEEncode", { pixels: o(scaled), vae }));
  if (p.mask) {
    // the painted area, at the working size: only that part is redrawn
    const size = g.add("GetImageSize", { image: o(scaled) });
    const asImg = g.add("MaskToImage", { mask: o(g.add("LoadImageMask", { image: p.mask, channel: "red" })) });
    const fitted = g.add("ImageScale", { image: o(asImg), upscale_method: "bilinear", width: o(size, 0), height: o(size, 1), crop: "disabled" });
    lat = o(g.add("SetLatentNoiseMask", { samples: lat, mask: o(g.add("ImageToMask", { image: o(fitted), channel: "red" })) }));
  }
  const pos = g.add("CLIPTextEncode", { text: withTriggers(p.instruction, p.loras ?? []), clip });
  const neg = g.add("CLIPTextEncode", { text: [p.negative, ADULT_NEG].filter(Boolean).join(", "), clip });
  const ks = g.add("KSampler", {
    model, seed: p.seed, steps: p.steps, cfg: p.cfg, sampler_name: p.sampler, scheduler: p.scheduler,
    positive: o(pos), negative: o(neg), latent_image: lat, denoise: p.denoise ?? 0.55,
  });
  let img = o(g.add("VAEDecode", { samples: o(ks), vae }));
  if (p.mask) img = pasteMasked(g, src, img, p.mask, p.maskSoftness);
  g.add("SaveImage", { images: img, filename_prefix: p.prefix }, "result");
  return g.graph;
}


// ---------------------------------------------------------------- Character import (local LLM reads a profile)
export const EXTRACT_GUIDE = `Read the character profile below and extract ONLY what is needed to draw this character.
Answer with ONE JSON object and nothing else, exactly these keys:
{"name": "", "age": 0, "gender": "female|male|other", "hair": "", "eyes": "", "body": "", "ethnicity": "", "outfit": "", "details": "", "personality": ""}
Rules:
- "age" is a number. If the profile gives no clear age, use 0.
- Each field is a short visual phrase (a few words). "details" = distinctive marks, accessories, posture.
- "personality" = 2-4 words that would show on the face (e.g. calm, teasing, tired).
- Ignore backstory, chat rules, behaviour and anything else that isn't how they look.

PROFILE:
`;

export const LOOK_GUIDE = `Look at the character in the picture and describe ONLY how they look, so an artist could draw them again.
Answer with ONE JSON object and nothing else, exactly these keys:
{"age": 0, "gender": "female|male|other", "style": "anime|realistic", "hair": "", "eyes": "", "body": "", "ethnicity": "", "outfit": "", "details": "", "personality": ""}
Rules:
- "age" is your best estimate of their apparent age as a number. If they could be under 18, or you can't tell, use 0.
- "style": "anime" for anime/manga/cartoon art, "realistic" for photos and realistic renders.
- Each other field is a short visual phrase (a few words): hair colour + length + style, eye colour, build, skin/ethnicity, every visible piece of clothing with colours, then distinctive marks, accessories, tattoos, makeup.
- "personality" = 2-4 words for the expression (e.g. calm, teasing, tired).`;

/** read a character's look from a picture (Fable 9B with its vision projector) */
export function buildDescribeCharacter(image: string, seed: number): ApiGraph {
  const g = new G();
  const img = g.add("LoadImage", { image });
  const w = g.add("LLMTextProcessor", {
    model: M.llmWriter, mmproj: M.llmWriterVision, system_prompt: "none", prompt: LOOK_GUIDE,
    max_tokens: 600, temperature: 0.2, top_p: 0.8, top_k: 20, repeat_penalty: 1.05, ctx_size: 16384,
    memory_mode: "auto", n_gpu_layers: 99, n_cpu_moe_layers: 1, seed: seed % 2 ** 31, timeout_seconds: 300, reasoning: "off", image: o(img),
  });
  g.add("PreviewAny", { source: o(w) }, "character");
  return g.graph;
}

export const SHEET_VIEWS = ["front", "left", "back", "threeq"] as const;
/** one high-resolution turnaround sheet (front, left side, back, 3/4) of the character in `image`, in a single picture */

export function buildExtractCharacter(profile: string, seed: number): ApiGraph {
  const g = new G();
  const w = g.add("LLMTextProcessor", {
    model: M.llmWriter, mmproj: "none", system_prompt: "none", prompt: EXTRACT_GUIDE + profile.slice(0, 24000),
    max_tokens: 600, temperature: 0.2, top_p: 0.8, top_k: 20, repeat_penalty: 1.05, ctx_size: 16384,
    memory_mode: "auto", n_gpu_layers: 99, n_cpu_moe_layers: 1, seed: seed % 2 ** 31, timeout_seconds: 300, reasoning: "off",
  });
  g.add("PreviewAny", { source: o(w) }, "character");
  return g.graph;
}

// ---------------------------------------------------------------- Animate (MiniMax H3)
export interface VideoRef { file: string; start: number; end: number; useSound: boolean }
export interface AnimateOpts extends Omit<SamplerOpts, "cfg"> {
  mode: "ref" | "i2v" | "loop" | "fl";
  prompt: string;
  /** keep out of the video: H3 (CFG-distilled) has no negative prompt — it gets a plain "Avoid: …" line its text model reads */
  avoid?: string;
  /** music when the prompt says nothing about it (a planned prompt has its own SOUND lines) */
  music?: "score" | "scene" | "none";
  /** mouths closed and still (default) — or "talk" */
  mouth?: "closed" | "talk";
  images: string[]; // ref mode: <Picture n>; i2v/loop: [first]; fl: [first, last]
  videos: VideoRef[];
  audios: string[];
  seconds: number;
  width: number;
  height: number;
  turbo: boolean;
  loras: LoraPick[];
  refImageSize: "match" | "max";
  lowMemDecode: boolean;
  prefix: string;
  /** split across this many cards with Raylight (sequence parallel); 1 or unset = one card, as always */
  ray?: number;
  /** straight out of the model: no in-between frames, no upscale (Live pack clips are re-encoded to the site's size) */
  plain?: boolean;
  /** copy a clip's motion exactly: its depth (Video Depth Anything, steady across frames) steers the video through the MiniMax H3 Fun
   *  ControlNet — your characters (reference pictures) or your first frame, moving like the people in the clip */
  motion?: { file: string; start: number; end: number; strength: number; endAt: number };
  /** ref mode: pictures pinned at exact frames of the video (0 = first, -1 = last) with ComfyUI's MiniMax H3 Add Guide —
   *  so a clip can start (and end) on her still while her sheets and her room go in as reference pictures */
  guides?: { image: string; frame: number }[];
  /** an anime video: no realistic-skin LoRA */
  anime?: boolean;
  /** her pictures as an H3 RefMod (ComfyUI-MiniMaxH3Mod): encoded once into an identity reference and added to the conditioning —
   *  works with plain image → video, no <Picture n> labels. `copies` repeats it for a stronger hold (2-3 is the sweet spot) */
  refmod?: { images: string[]; copies: number };
}

// Mouths: by default nobody in a video talks, mouths words, sings or lip-syncs. H3 follows what a prompt says is there far
// better than "no …" (it has no negative prompt), so the main line describes closed, still lips and where the feeling
// shows instead; the Avoid line backs it up, and the planner is told the same (no dialogue, no speech in SOUND lines).
export const MOUTH_LINE = "Mouths stay softly closed and still for the whole video: nobody talks, mouths words, whispers, sings or lip-syncs, and every jaw stays relaxed. Feelings show through the eyes, brows, breathing, posture and hands, with at most a gentle closed-lip smile. No dialogue and no voices on the soundtrack.";
export const MOUTH_AVOID = "talking, moving lips, lip-sync, mouthing words, open-mouth speech, singing";
export const MOUTH_PLAN = "Mouths: closed. Nobody speaks, mouths words, whispers, sings or lip-syncs at any moment — write no dialogue, no lines in quotes and no SOUND lines with speech or voices. In every cut, say that each person's lips stay softly closed and still (a closed-lip smile is fine), and show feeling through the eyes, brows, breathing, posture and hands instead.";
/** the H3 prompt with the closed-mouth line (unless mouths may move) */
export function withMouth(prompt: string, mouth?: "closed" | "talk"): string {
  if (mouth === "talk" || !prompt.trim()) return prompt;
  return `${prompt.trimEnd()}\n\n${MOUTH_LINE}`;
}
const mouthAvoid = (avoid: string | undefined, mouth?: "closed" | "talk") =>
  mouth === "talk" ? avoid : [avoid?.trim().replace(/[\s,;.]+$/, ""), MOUTH_AVOID].filter(Boolean).join(", ");

/** "Avoid: text, watermarks." after the prompt: H3's text model (Qwen3-VL) reads it as plain language */
export function withAvoid(prompt: string, avoid?: string): string {
  const a = (avoid ?? "").replace(/\s+/g, " ").replace(/^[\s,;.]+|[\s,;.]+$/g, "");
  return a ? `${prompt.trimEnd()}\n\nAvoid: ${a}.` : prompt;
}

export function buildAnimate(p: AnimateOpts): ApiGraph {
  const g = new G();
  const ref = p.mode === "ref";
  // Eros Max: one merged model for every kind of video (its own turbo deltas are baked in, so the turbo LoRA stays off)
  const eros = h3ErosOn();
  const unet = g.add("UNETLoader", { unet_name: eros ? M.h3Eros : ref ? M.h3Ref : M.h3FL, weight_dtype: "default" });
  let model: Link = o(unet);
  let steps = p.steps;
  // turbo: the official 4-step LoRA for reference videos; the FL2V 8-step one (lightx2v) for image → video, first → last and
  // loops (Speed-ups → Faster video steps)
  const flTurbo = p.turbo && !ref && !eros && speedOn("videoTurbo");
  if (p.turbo && ref && !eros) {
    model = o(g.add("LoraLoaderModelOnly", { model, lora_name: M.h3TurboRef, strength_model: 1 }));
    steps = 4;
  } else if (flTurbo) {
    model = o(g.add("LoraLoaderModelOnly", { model, lora_name: M.h3TurboFl8, strength_model: 1 }, "Faster video steps (Speed-ups)"));
    steps = 8;
  }
  for (const l of activeLoras(p.loras)) model = o(g.add("LoraLoaderModelOnly", { model, lora_name: l.name, strength_model: l.strength }));
  // realistic skin (fal's Realism People LoRA, trigger word at the start of the prompt) — not for anime
  const real = realismOn() && !p.anime;
  if (real) model = o(g.add("LoraLoaderModelOnly", { model, lora_name: M.h3Realism, strength_model: 0.8 }, "Realistic skin"));
  const promptIn = real ? `${REALISM_TRIGGER} ${p.prompt}` : p.prompt;
  // several cards (Raylight): the same LoRAs, loaded into its workers instead (Eros Max needs its own shift patch: one card)
  const ray = (p.ray ?? 1) > 1 && !eros;
  const rayN = p.ray ?? 1;
  const rayLoras = [...(p.turbo && ref ? [{ name: M.h3TurboRef, strength: 1 }] : flTurbo ? [{ name: M.h3TurboFl8, strength: 1 }] : []), ...activeLoras(p.loras), ...(real ? [{ name: M.h3Realism, strength: 0.8 }] : [])];
  // Eros Max beta6: its author's "10/3 shift" (video 10, audio 3; the official files keep their own 12/3) — ComfyUI's own node
  if (eros) model = o(g.add("MiniMaxH3SigmaShift", { model, shift_video: 10, shift_audio: 3 }));
  // Optional Deooeo First-Block Cache speedup (only inserted when node is installed AND user opted in under Animate → Advanced)
  if (h3CacheOn() && !ray) {
    model = o(g.add(H3_CACHE_NODE, { model, start_percent: 0.1, end_percent: 0.95, threshold: 0.1, max_consecutive_hits: 2, temporal_guard: false, mode: "H3 Fast — 0.10 / max 2" }, "H3 First-Block Cache"));
  }
  model = fastAttn(g, model);
  const clip = g.add("CLIPLoader", { clip_name: M.h3TE, type: "minimax", device: "default" });
  const vae = g.add("VAELoader", { vae_name: M.h3Vae });
  const avae = g.add("VAELoader", { vae_name: M.h3AudioVae });
  const length = h3Frames(p.seconds);

  let cond: string;
  let pos: Link | undefined;
  if (ref) {
    const inputs: Inputs = {
      clip: o(clip), prompt: withAvoid(withMouth(withMusic(withTriggers(promptIn, p.loras), p.music), p.mouth), mouthAvoid(p.avoid, p.mouth)), width: p.width, height: p.height, length, ref_image_size: p.refImageSize,
      vae: o(vae), audio_vae: o(avae),
    };
    p.images.slice(0, 9).forEach((f, i) => (inputs[`ref_images.ref_image_${i}`] = o(g.add("LoadImage", { image: f }))));
    p.videos.slice(0, 3).forEach((v, i) => {
      const fps = 24;
      const vid = g.add("VHS_LoadVideo", {
        video: v.file, force_rate: fps, custom_width: 0, custom_height: 480,
        frame_load_cap: Math.max(1, Math.round((v.end - v.start) * fps)), skip_first_frames: Math.round(v.start * fps),
        select_every_nth: 1, format: "None",
      });
      inputs[`ref_videos.ref_video_${i}`] = o(vid, 0);
      if (v.useSound) inputs[`ref_video_audios.ref_video_audio_${i}`] = o(vid, 2);
    });
    p.audios.slice(0, 3).forEach((f, i) => (inputs[`ref_audios.ref_audio_${i}`] = o(g.add("LoadAudio", { audio: f }))));
    cond = g.add("MiniMaxH3ReferenceToVideo", inputs);
    // pinned frames: each Add Guide puts one picture at one frame (chained, so first and last can both be pinned)
    for (const gd of p.guides ?? []) {
      const img = g.add("LoadImage", { image: gd.image });
      pos = o(g.add("MiniMaxH3AddGuide", { positive: pos ?? o(cond, 0), vae: o(vae), latent: o(cond, 1), image: o(img), frame_idx: gd.frame }, gd.frame === 0 ? "Start on this frame" : "End on this frame"));
    }
  } else {
    const first = p.images[0] ? g.add("LoadImage", { image: p.images[0] }) : null;
    const lastFile = p.mode === "loop" ? p.images[0] : p.mode === "fl" ? p.images[1] : undefined;
    const last = lastFile ? (lastFile === p.images[0] && first ? first : g.add("LoadImage", { image: lastFile })) : null;
    cond = g.add("MiniMaxH3ImageToVideo", {
      clip: o(clip), vae: o(vae), prompt: withAvoid(withMouth(withMusic(withTriggers(promptIn, p.loras), p.music), p.mouth), mouthAvoid(p.avoid, p.mouth)), width: p.width, height: p.height, length,
      ...(first ? { first_frame: o(first) } : {}), ...(last ? { last_frame: o(last) } : {}),
    });
  }
  if (p.refmod?.images.length) {
    // her pictures, encoded in memory as one identity RefMod (nothing saved), then added to the conditioning (after any pinned frames)
    const ex: Inputs = { name: "her", mode: "Full Reference", concept_type: "identity", background_retention: 0, vae: o(vae), ref_resolution: 1024, pool_h: 16, pool_w: 16,
      latent_frames: 16, identity: 0, merge: false, motion_only: false, multiplier: Math.max(1, Math.min(3, p.refmod.copies)), max_tokens: 0, description: "", save: false };
    p.refmod.images.slice(0, 8).forEach((f, i) => (ex[`refs_image.ref_image_${i}`] = o(g.add("LoadImage", { image: f }))));
    const mods = g.add("MiniMaxH3RefModExtract", ex, "Her identity (RefMod)");
    pos = o(g.add("MiniMaxH3RefModApply", { conditioning: pos ?? o(cond, 0), mods: o(mods), override: false, retention: 1, curve_direction: "constant", scramble_seed: -1, curve_shape: "linear", curve_value: 1 }));
  }
  if (p.motion) {
    // the clip at 24 fps from its start, as many frames as this video has, cut to this video's size; its depth frame by frame;
    // then ComfyUI's own H3 Fun ControlNet on the model (a shorter clip holds its last frame; a longer one is cut)
    const m = p.motion;
    const clip0 = g.add("VHS_LoadVideo", { video: m.file, force_rate: 24, custom_width: 0, custom_height: 0,
      frame_load_cap: Math.max(1, Math.min(length, Math.round((m.end - m.start) * 24) || length)), skip_first_frames: Math.round(m.start * 24), select_every_nth: 1, format: "None" });
    const sized = g.add("ImageScale", { image: o(clip0, 0), upscale_method: "bilinear", width: p.width, height: p.height, crop: "center" });
    // Video Depth Anything: the whole clip at once (steady from frame to frame, one normalisation for the clip), then back
    // to exactly this video's size — the control video has to match it
    const vda = g.add("LoadVideoDepthAnythingModel", { model: M.videoDepth });
    const vd = g.add("VideoDepthAnythingProcess", { vda_model: o(vda), images: o(sized), input_size: 518, max_res: 1280, precision: "fp16" });
    const vdi = g.add("VideoDepthAnythingOutput", { depths: o(vd), colormap: "gray" });
    const depth = g.add("ImageScale", { image: o(vdi), upscale_method: "bilinear", width: p.width, height: p.height, crop: "disabled" });
    const patch = g.add("ModelPatchLoader", { name: M.h3Motion });
    model = o(g.add("MiniMaxH3FunControlNetApply", { model, model_patch: o(patch), vae: o(vae), strength: m.strength, start_percent: 0, end_percent: m.endAt, control_video: o(depth) }, "Copy its motion (H3 depth control)"));
  }
  const sampler = g.add("KSamplerSelect", { sampler_name: p.sampler });
  let out: string;
  if (ray && rayN > 1 && !p.motion) {
    // Raylight (github.com/komikndr/raylight): the model loads on every card and each step's frames are split across them
    // (Ulysses sequence parallel) — the same model, LoRAs and sampler, just N cards working on one video
    const actors = rayActors(g, rayN, ref ? M.h3Ref : M.h3FL, rayLoras);
    const guider = g.add("RayBasicGuider", { ray_actors: o(actors), conditioning: pos ?? o(cond, 0) });
    const sigmas = g.add("RayBasicScheduler", { ray_actors: o(actors), scheduler: p.scheduler, steps, denoise: 1 });
    out = g.add("XFuserSamplerCustomAdvanced", { add_noise: true, noise_seed: p.seed, guider: o(guider), sampler: o(sampler), sigmas: o(sigmas), latent_image: o(cond, 1) });
  } else {
    const noise = g.add("RandomNoise", { noise_seed: p.seed });
    const guider = g.add("BasicGuider", { model, conditioning: pos ?? o(cond, 0) });
    const sigmas = g.add("BasicScheduler", { model, scheduler: p.scheduler, steps, denoise: 1 });
    out = g.add("SamplerCustomAdvanced", { noise: o(noise), guider: o(guider), sampler: o(sampler), sigmas: o(sigmas), latent_image: o(cond, 1) });
  }
  const frames = p.lowMemDecode
    ? g.add("VAEDecodeTiled", { samples: o(out), vae: o(vae), tile_size: 512, overlap: 64, temporal_size: 64, temporal_overlap: 8 })
    : g.add("VAEDecode", { samples: o(out), vae: o(vae) });
  const audio = g.add("VAEDecodeAudio", { samples: o(out), vae: o(avae) });
  // smoother: RIFE puts a frame between every two (24 → 48 fps, same length and sound), as most community H3 workflows do
  const it = interpOn();
  const smooth = it.on && !p.plain ? g.add("FrameInterpolate", { interp_model: o(g.add("FrameInterpolationModelLoader", { model_name: M.rife })), images: o(frames), [it.widget]: 2 }) : null;
  // RTX Video Super Resolution: the finished frames enlarged to about 1080p on the long side (fast — NVIDIA's video upscaler, not
  // another diffusion pass), so a quick 0.5 MP video comes out sharp enough to post. "HIGHBITRATE" = for clean sources like these
  const upBy = Math.round(Math.min(4, 1920 / Math.max(p.width, p.height)) * 100) / 100;
  const up = rtxOn() && upBy >= 1.1 && !p.plain ? g.add("RTXVideoSuperResolution", { images: o(smooth ?? frames), resize_type: "scale by multiplier", "resize_type.scale": upBy,
    quality: "HIGHBITRATE_ULTRA", strength: 1, image_encoding: "8-bit RGB" }) : null;
  const video = g.add("CreateVideo", { images: o(up ?? smooth ?? frames), fps: smooth ? 48 : 24, audio: o(audio) });
  g.add("SaveVideo", { video: o(video), filename_prefix: p.prefix, format: "auto", "format.codec": "auto" }, "result");
  return g.graph;
}

// ---------------------------------------------------------------- Prompt helper (local LLMs)
export interface PromptRefPicture { file: string; tag: string; label: string }
/** "Swap the person" — H3 Relay's Character Swap V1.5 recipe (github.com/akatz-ai/h3-relay, example_workflows/toolkit/
 *  H3-Character-Swap.api.json), node for node: the source video is the base (its movement, camera, background and sound stay);
 *  SAM 3.1 finds the person from words on the first frame and tracks them through every frame; only that person is redrawn,
 *  from the reference pictures, by Ref2VA + the FL2V 8-step turbo + the Character Swap LoRA. Long clips go in overlapping
 *  windows (124 frames, 18 carried over) inside a native loop, then the source's own audio is put back. */
export function buildSwap(p: { video: string; pictures: string[]; who: string; pick: "largest" | "leftmost" | "rightmost"; resolution: "480" | "768";
  seconds: number; /** the whole prompt (swapPrompt, or your own edit of it) */ prompt: string; seed: number; kitchen: boolean; prefix: string;
  /** lock the motion: each window's depth (Video Depth Anything) steers H3 through the Fun ControlNet, so she moves exactly like the
   *  person she replaces — and takes on their outline (hair length, build), so it's for people of a similar shape */
  depth?: { strength: number; endAt: number } }): ApiGraph {
  const g = new G();
  const unet = g.add("UNETLoader", { unet_name: M.h3Ref, weight_dtype: "default" });
  let model: Link = o(g.add("MiniMaxH3SigmaShift", { model: o(unet), shift_video: 12, shift_audio: 3 }));
  if (p.kitchen) model = o(g.add("ModelAttentionBackend", { model, attention: "comfy kitchen attention" }));
  const clip = g.add("CLIPLoader", { clip_name: M.h3TE, type: "minimax", device: "default" });
  const text = g.add("H3RelayTextMemory", { clip: o(g.add("SelectCLIPDevice", { clip: o(clip), device: "gpu:0" })) });
  const vvae = g.add("VAELoader", { vae_name: M.h3VaeFp16 });
  const avae = g.add("VAELoader", { vae_name: M.h3AudioVae });
  const turbo = g.add("LoraLoaderModelOnly", { model, lora_name: M.h3TurboFl8, strength_model: 1 });
  const adapter = g.add("LoraLoaderModelOnly", { model: o(turbo), lora_name: M.h3Swap, strength_model: 1 });
  const source = g.add("LoadVideo", { file: p.video });
  const prep = g.add("H3RelayPrepareSource", { video: o(source), resolution: p.resolution, duration_seconds: Math.max(0, p.seconds), missing_audio: "silence" });
  const dims = g.add("GetImageSize", { image: o(prep) });
  // who to replace: SAM 3.1 on the first frame, the one you picked if several match, then tracked through the whole clip
  const sam = g.add("CheckpointLoaderSimple", { ckpt_name: M.sam3 });
  const subject = g.add("CLIPTextEncode", { clip: o(sam, 1), text: p.who || "person" });
  const first = g.add("ImageFromBatch", { image: o(prep), batch_index: 0, length: 1 });
  const detect = g.add("SAM3_Detect", { model: o(sam), image: o(first), conditioning: o(subject), threshold: 0.35, refine_iterations: 2, individual_masks: true });
  const select = g.add("H3RelaySelectMask", { masks: o(detect), selection: p.pick, index: 0 });
  const track = g.add("SAM3_VideoTrack", { model: o(sam), images: o(prep), initial_mask: o(select), conditioning: o(subject), detection_threshold: 0.5, max_objects: 1, detect_interval: 1 });
  const masks = g.add("SAM3_TrackToMask", { track_data: o(track), object_indices: "" });
  const recover = g.add("H3RelayRecoverMasks", { masks: o(masks), images: o(prep), source_frames: o(prep, 5), model: o(sam), conditioning: o(subject), selection: o(select, 1), recover_empty_frames: true });
  const expand = g.add("H3RelayExpandMask", { masks: o(recover), images: o(prep), source_frames: o(prep, 5), expansion_px: 64 });
  // overlapping windows in a native loop
  const plan = g.add("H3RelayWindowPlan", { source_frames: o(prep, 5), window_frames: "124", history_frames: "18", seed: p.seed, schedule: "adaptive", seed_mode: "fixed", seed_overrides: "{}" });
  const start = g.add("StartLoop", { mode: "simple", "mode.num_iterations": o(plan, 2), cache_iterations: false });
  const win = g.add("H3RelayWindowInputs", { source: o(prep), window: o(plan, 3), iteration_index: o(start), previous: o(start, 4), reference_history: true, fps: 24,
    resize_anchor: true, history_audio_mode: "source", source_audio: o(prep, 1), mask: o(expand) });
  const prompt = p.prompt.trim() || swapPrompt({ pictures: p.pictures.length, who: p.who });
  const refs: Inputs = {};
  p.pictures.slice(0, 8).forEach((f, i) => (refs[`ref_images.ref_image_${i}`] = o(g.add("LoadImage", { image: f }))));
  const cond = g.add("MiniMaxH3ReferenceToVideo", { clip: o(text), prompt, width: o(dims, 0), height: o(dims, 1), length: o(win, 8), ref_image_size: "match",
    "ref_videos.ref_video_0": o(win, 5), ...refs, vae: o(vvae), audio_vae: o(avae), "ref_audios.ref_audio_0": o(win, 6) });
  const hist = g.add("H3RelayApplyHistory", { positive: o(cond), latent: o(cond, 1), vae: o(vvae), audio_vae: o(avae), frames: o(win, 3), history_frames: o(win, 7),
    first_frame_guide: false, target_audio_guide: true, audio: o(win, 4) });
  const enc = g.add("VAEEncode", { pixels: o(win), vae: o(vvae) });
  const edit = g.add("H3RelayApplyEditMask", { latent: o(hist, 1), source_latent: o(enc), mask: o(win, 1) });
  const guide = g.add("MiniMaxH3AddGuide", { positive: o(hist), latent: o(edit), frame_idx: 0, audio_vae: o(avae), audio: o(win, 2) });
  let swapModel: Link = o(adapter);
  if (p.depth) {
    // this window's frames (history included, so it lines up with the latent) → depth, steady across frames → H3's own depth ControlNet
    const vda = g.add("LoadVideoDepthAnythingModel", { model: M.videoDepth });
    const vd = g.add("VideoDepthAnythingProcess", { vda_model: o(vda), images: o(win), input_size: 518, max_res: 1280, precision: "fp16" });
    const vdi = g.add("VideoDepthAnythingOutput", { depths: o(vd), colormap: "gray" });
    const depthImg = g.add("ImageScale", { image: o(vdi), upscale_method: "bilinear", width: o(dims, 0), height: o(dims, 1), crop: "disabled" });
    const patch = g.add("ModelPatchLoader", { name: M.h3Motion });
    swapModel = o(g.add("MiniMaxH3FunControlNetApply", { model: swapModel, model_patch: o(patch), vae: o(vvae), strength: p.depth.strength, start_percent: 0, end_percent: p.depth.endAt, control_video: o(depthImg) }, "Lock the motion (depth)"));
  }
  const mem = g.add("H3RelaySamplingMemory", { model: swapModel, latent: o(edit), conditioning: o(guide), activation_memory_gib: 17 });
  const guider = g.add("CFGGuider", { model: o(mem), positive: o(guide), negative: o(guide), cfg: 1 });
  const sample = g.add("SamplerCustomAdvanced", { noise: o(g.add("RandomNoise", { noise_seed: o(win, 10) })), guider: o(guider),
    sampler: o(g.add("KSamplerSelect", { sampler_name: "er_sde" })), sigmas: o(g.add("BasicScheduler", { model: o(adapter), scheduler: "normal", steps: 8, denoise: 1 })), latent_image: o(edit) });
  const dec = g.add("VAEDecode", { samples: o(g.add("LTXVSeparateAVLatent", { av_latent: o(sample) })), vae: o(vvae) });
  const append = g.add("H3RelayAppendWindow", { frames: o(dec), window: o(win, 12), previous: o(start, 4) });
  const end = g.add("EndLoop", { output_value: o(append), next_iteration_value: o(append), accumulate: false });
  const fin = g.add("H3RelayFinishWindows", { state: o(end), audio_mode: "source", source_audio: o(prep, 1) });
  const video = g.add("CreateVideo", { images: o(fin), fps: o(fin, 2), audio: o(fin, 1) });
  g.add("SaveVideo", { video: o(video), filename_prefix: p.prefix, format: "auto", "format.codec": "auto" }, "result");
  return g.graph;
}

/** the swap prompt, the way the LoRA's author works: start from the default (the model card's wording, with the tags the model
 *  was trained on — <Video 1> is the source clip, <Picture n> the character), then change bits when it struggles:
 *  - nothing swapped → add the character's NAME (and how they look);
 *  - it removed something you wanted → add it to the KEEP list. */
export function swapPrompt(o: { pictures: number; who?: string; name?: string; look?: string; keep?: string; notes?: string }): string {
  const n = Math.max(1, Math.min(8, o.pictures));
  const tags = Array.from({ length: n }, (_, i) => `<Picture ${i + 1}>`);
  const pics = n === 1 ? tags[0] : `${tags.slice(0, -1).join(", ")} and ${tags[n - 1]}`;
  const who = (o.who ?? "").trim();
  const name = (o.name ?? "").trim();
  const keep = (o.keep ?? "").split(/[,\n;]+/).map((x) => x.trim()).filter(Boolean);
  return [
    `Replace the selected person${who && who !== "person" ? ` (the ${who})` : ""} in <Video 1> with ${name ? `${name}, ` : ""}the character in ${pics}${n > 1 ? ` — every picture shows this same character` : ""}.`,
    o.look?.trim() ? `${name || "The character"}: ${o.look.trim().replace(/\.?$/, ".")}` : "",
    `Keep ${name ? `${name}'s` : "the character's"} face, hair and clothing from ${n > 1 ? "the pictures" : tags[0]}.`,
    "Follow the source pose, gaze, expression and movement, and preserve the scene, the camera, the other people and the audio timing.",
    keep.length ? `Also preserve: ${keep.join(", ")}.` : "",
    (o.notes ?? "").trim().replace(/^./, (c) => c.toUpperCase()).replace(/([^.!?])$/, "$1."),
  ].filter(Boolean).join(" ");
}

/** Alissonerdx BFS H3 Character Swap v1.1 trained single-line prompt template (keep `body_swap:` at position 0!). */
export function bfsSwapPrompt(o: { details?: string; who?: string; notes?: string; pictures?: number }): string {
  const n = Math.max(1, Math.min(8, o.pictures ?? 1));
  const picRef = n === 1 ? "<Picture 1>" : `${Array.from({ length: n }, (_, i) => `<Picture ${i + 1}>`).slice(0, -1).join(", ")} and <Picture ${n}>`;
  const details = (o.details ?? "").trim().replace(/\.+$/, "") || "adult woman";
  const who = (o.who ?? "").trim();
  const targetClause = who && !/^person$/i.test(who)
    ? `only the ${who} in the guide video is replaced: their face, hair, body and clothing become <Subject 1>.`
    : "only the main subject of the guide video is replaced: its face, hair, body and clothing become <Subject 1>.";
  const extra = (o.notes ?? "").trim();
  const extraSentence = extra ? ` ${extra.replace(/([^.!?])$/, "$1.")}` : "";
  return (
    `body_swap: subject_definitions: <Subject 1> is the ${details} shown in ${picRef}, whose identity, face, head, hair or fur, skin, body shape, proportions and clothing define the character in the target video. ` +
    `The guide video provides the scene and the performance: its background, environment, lighting, camera, framing, body pose, hand and arm movement, head rotation, gaze direction, lip movement and facial expression, frame by frame; ${targetClause} ` +
    `summary: [video generation + reference] Replace the guide subject with <Subject 1>, keeping the scene, camera and the complete motion and performance of the guide video. ` +
    `detailed_description: [Shot 1] <Subject 1> takes the exact place of the guide subject and moves with the same timing, body pose, gestures, head motion, gaze, speech and facial expressions, while keeping the complete identity from ${picRef}: facial structure, hair or fur, skin, body shape and clothing stay stable in every frame. ` +
    `The background, lighting, colors and camera of the guide video are preserved. Prevent identity drift, clothing changes, texture crawling and flicker.${extraSentence}`
  );
}

export interface BfsVideoSwapOpts {
  video: string;
  start: number;
  end: number;
  hasAudio?: boolean;
  useAudio?: boolean;
  pictures: string[];
  width: number;
  height: number;
  prompt: string;
  seed: number;
  /** true = 8-step DMD turbo (euler/simple); false = undistilled res_multistep/simple (default 20 steps, or custom `steps`) */
  turbo: boolean;
  /** explicit step count for undistilled runs (e.g. 14 = Balanced Fast, 20 = Hero). Ignored when turbo=true (always 8). */
  steps?: number;
  /** optional ComfyUI native EasyCache residual caching on undistilled single-card runs (1.6-1.9x speedup, zero turbo softness) */
  easyCache?: { threshold: number; startPercent?: number; endPercent?: number } | false;
  /** override turbo LoRA path (e.g. fallback to h3TurboFl8 if DMD turbo isn't downloaded yet) */
  turboLora?: string;
  /** BFS H3 Character Swap v1.1 LoRA strength (default 1.0) */
  strength?: number;
  /** extra user H3 LoRAs (e.g. MysticXXX_MMH3-V4 for explicit clips) */
  loras?: LoraPick[];
  /** anime clip: skip realistic skin LoRA (r34l1sm) */
  anime?: boolean;
  /** auto-cut out reference picture(s) onto neutral #808080 grey with BiRefNetRMBG so her old background never bleeds in */
  cutoutRef?: boolean;
  /** append FlashVSR+ Turbo 2x temporal diffusion video upscaler (turns fast 576x1024 into crisp 2K without 2D GAN flicker) */
  flashvsr2x?: boolean;
  /** split across N GPUs with Raylight Ulysses sequence parallel (2-3.5x faster on multi-GPU Vast rentals) */
  ray?: number;
  lowMemDecode?: boolean;
  kitchen?: boolean;
  plain?: boolean;
  prefix: string;
}

/** Inject realism/LoRA triggers into a BFS prompt while keeping `body_swap:` strictly at position 0. */
function injectBfsTriggers(prompt: string, addRealism: boolean, loras: LoraPick[]): string {
  const extra = withTriggers("", loras).replace(/,\s*$/, "").trim();
  const prefix = [addRealism ? REALISM_TRIGGER : "", extra].filter(Boolean).join(", ");
  if (!prefix) return prompt;
  if (/^body_swap:\s*/i.test(prompt)) {
    const rest = prompt.replace(/^body_swap:\s*/i, "");
    return rest.toLowerCase().includes(prefix.toLowerCase()) ? prompt : `body_swap: ${prefix}, ${rest}`;
  }
  return `${prefix}, ${prompt}`;
}

/** BFS H3 Character Swap v1.1 (Alissonerdx) using 100% native ComfyUI MiniMax H3 nodes + BiRefNetRMBG #808080 cutout:
 *  - Guide video goes straight into MiniMaxH3AddGuide(frame_idx=0) — no SAM masking required!
 *  - Character reference goes through BiRefNetRMBG(#808080) -> 0.5 MP -> MiniMaxH3ReferenceToVideo (<Picture 1>)
 *  - Uses full FP16 video VAE, MiniMaxH3SigmaShift(12, 3), comfy kitchen attention, r34l1sm skin realism, optional extra H3 LoRAs,
 *    snapped-down 17k+5 frame count (zero unguided tail frames), and either 20-step Hero or 8-step DMD turbo. */
export function buildBfsVideoSwap(p: BfsVideoSwapOpts): ApiGraph {
  const g = new G();
  const extraLoras = activeLoras(p.loras ?? []).filter((l) => !/character_swap|dmd_ref2va_8step|ref2v_turbo|fl2v_turbo/i.test(l.name));
  const real = realismOn() && !p.anime && !extraLoras.some((l) => /h3-realism-people/i.test(l.name));
  const steps = p.turbo ? 8 : Math.max(8, Math.min(35, Math.round(p.steps ?? 20)));
  const rayN = p.ray ?? 1;
  const useRay = rayN > 1;

  const clip = g.add("CLIPLoader", { clip_name: M.h3TE, type: "minimax", device: "default" });
  const vvae = g.add("VAELoader", { vae_name: M.h3VaeFp16 });
  const avae = g.add("VAELoader", { vae_name: M.h3AudioVae });

  const span = Math.max(0.5, Math.min(15, (p.end || 5) - (p.start || 0)));
  // Snap DOWN to largest 17k+5 <= clip frames so every frame has real guide video conditioning (zero tail jitter)
  const length = h3FramesFloor(span);

  // Guide video: loaded at 24 fps for the selected trim range and matched cleanly to target width×height
  const vid = g.add("VHS_LoadVideo", {
    video: p.video, force_rate: 24, custom_width: 0, custom_height: 0,
    frame_load_cap: length, skip_first_frames: Math.max(0, Math.round((p.start || 0) * 24)),
    select_every_nth: 1, format: "None",
  }, "Guide video");
  const guideFrames = g.add("ImageScale", { image: o(vid, 0), upscale_method: "lanczos", width: p.width, height: p.height, crop: "center" });

  // Reference character picture(s): optional on-the-fly #808080 BiRefNet cutout (Alissonerdx node #868) + 0.5 MP scale (#866)
  const refInputs: Inputs = {};
  p.pictures.slice(0, 8).forEach((f, i) => {
    let img: Link = o(g.add("LoadImage", { image: f }));
    if (p.cutoutRef !== false) img = o(matte(g, img, "Color", "#808080"));
    img = o(g.add("ImageScaleToTotalPixels", { image: img, upscale_method: "lanczos", megapixels: 0.5, resolution_steps: 16 }));
    refInputs[`ref_images.ref_image_${i}`] = img;
  });

  const keepAudio = !!p.hasAudio && p.useAudio !== false;
  const basePrompt = p.prompt.trim() || bfsSwapPrompt({ pictures: p.pictures.length });
  const finalPrompt = injectBfsTriggers(basePrompt, real, extraLoras);
  const cond = g.add("MiniMaxH3ReferenceToVideo", {
    clip: o(clip), prompt: finalPrompt, width: p.width, height: p.height, length,
    ref_image_size: "match", vae: o(vvae), audio_vae: o(avae), ...refInputs,
  });
  const guide = g.add("MiniMaxH3AddGuide", {
    positive: o(cond, 0), latent: o(cond, 1), vae: o(vvae), image: o(guideFrames), frame_idx: 0,
    ...(keepAudio ? { audio_vae: o(avae), audio: o(vid, 2) } : {}),
  }, "Guide video latent");

  const sampler = g.add("KSamplerSelect", { sampler_name: p.turbo ? "euler" : "res_multistep" });
  let out: string;
  if (useRay) {
    // Multi-GPU Ulysses sequence parallel via Raylight (2-3.5x faster on 2-4x RTX 5090 rentals)
    const rayLoras = [
      ...(p.turbo ? [{ name: p.turboLora || M.h3BfsTurbo8, strength: 1 }] : []),
      { name: M.h3BfsSwap, strength: p.strength ?? 1 },
      ...extraLoras.map((l) => ({ name: l.name, strength: l.strength })),
      ...(real ? [{ name: M.h3Realism, strength: 0.65 }] : []),
    ];
    const actors = rayActors(g, rayN, M.h3Ref, rayLoras);
    const guider = g.add("RayBasicGuider", { ray_actors: o(actors), conditioning: o(guide, 0) });
    const sigmas = g.add("RayBasicScheduler", { ray_actors: o(actors), scheduler: "simple", steps, denoise: 1 });
    out = g.add("XFuserSamplerCustomAdvanced", { add_noise: true, noise_seed: p.seed, guider: o(guider), sampler: o(sampler), sigmas: o(sigmas), latent_image: o(cond, 1) });
  } else {
    const unet = g.add("UNETLoader", { unet_name: M.h3Ref, weight_dtype: "default" });
    let model: Link = o(g.add("MiniMaxH3SigmaShift", { model: o(unet), shift_video: 12, shift_audio: 3 }));
    if (p.kitchen === true) model = o(g.add("ModelAttentionBackend", { model, attention: "comfy kitchen attention" }, "Faster attention (kitchen)"));
    else if (p.kitchen !== false) model = fastAttn(g, model);
    if (p.turbo) {
      model = o(g.add("LoraLoaderModelOnly", { model, lora_name: p.turboLora || M.h3BfsTurbo8, strength_model: 1 }, "BFS Swap 8-step turbo"));
    }
    model = o(g.add("LoraLoaderModelOnly", { model, lora_name: M.h3BfsSwap, strength_model: p.strength ?? 1 }, "BFS H3 Character Swap v1.1"));
    for (const l of extraLoras) model = o(g.add("LoraLoaderModelOnly", { model, lora_name: l.name, strength_model: l.strength }));
    if (real) model = o(g.add("LoraLoaderModelOnly", { model, lora_name: M.h3Realism, strength_model: 0.65 }, "Realistic skin"));
    if (!p.turbo && p.easyCache) {
      model = o(g.add("EasyCache", {
        model,
        reuse_threshold: p.easyCache.threshold,
        start_percent: p.easyCache.startPercent ?? 0.2,
        end_percent: p.easyCache.endPercent ?? 0.95,
        verbose: false,
      }, `EasyCache (${p.easyCache.threshold})`));
    }
    const noise = g.add("RandomNoise", { noise_seed: p.seed });
    const guider = g.add("BasicGuider", { model, conditioning: o(guide, 0) });
    const sigmas = g.add("BasicScheduler", { model, scheduler: "simple", steps, denoise: 1 });
    out = g.add("SamplerCustomAdvanced", { noise: o(noise), guider: o(guider), sampler: o(sampler), sigmas: o(sigmas), latent_image: o(cond, 1) });
  }

  const sep = g.add("LTXVSeparateAVLatent", { av_latent: o(out) });
  let framesNode = p.lowMemDecode || length > 180
    ? g.add("VAEDecodeTiled", { samples: o(sep, 0), vae: o(vvae), tile_size: 512, overlap: 64, temporal_size: 64, temporal_overlap: 8 })
    : g.add("VAEDecode", { samples: o(sep, 0), vae: o(vvae) });

  if (p.flashvsr2x && !p.plain) {
    const fsz = flashvsrSize(p.width, p.height);
    const fm = g.add("FlashVSR_SM_Model", {
      dit: M.flashvsrDit, lq_proj: M.flashvsrLqProj, prompt_embed: M.flashvsrPrompt, version: "plus_turbo",
    }, "FlashVSR+ Turbo Model");
    const fs = g.add("FlashVSR_SM_Sampler", {
      model: o(fm), image: o(framesNode), width: fsz.width, height: fsz.height,
      seed: Math.abs(Math.floor(p.seed)) % 2147483647, scale: 2,
      kv_ratio: 3.5, local_range: 11, sparse_ratio: 2.0, offload: true, chunk_q: 0, long_mode: false,
    }, "FlashVSR+ Turbo 2x");
    const fv = g.add("FlashVSR_SM_Vae", { vae: "none", tcd_encoder: M.flashvsrTcd }, "FlashVSR+ TCDecoder");
    framesNode = g.add("FlashVSR_SM_Decoder", {
      latent: o(fs), vae: o(fv), tiled: true, tile_size: 64, overlap: 16,
      temporal_size: 64, temporal_overlap: 8, color_fix: true, fix_method: "wavelet",
    }, "FlashVSR+ Wavelet Decode");
  }

  const it = interpOn();
  const smooth = it.on && !p.plain ? g.add("FrameInterpolate", { interp_model: o(g.add("FrameInterpolationModelLoader", { model_name: M.rife })), images: o(framesNode), [it.widget]: 2 }) : null;
  const upBy = Math.round(Math.min(4, 1920 / Math.max(p.width, p.height)) * 100) / 100;
  const up = !p.flashvsr2x && rtxOn() && upBy >= 1.1 && !p.plain ? g.add("RTXVideoSuperResolution", {
    images: o(smooth ?? framesNode), resize_type: "scale by multiplier", "resize_type.scale": upBy,
    quality: "HIGHBITRATE_ULTRA", strength: 1, image_encoding: "8-bit RGB",
  }) : null;
  const audio: Link = keepAudio ? o(vid, 2) : o(g.add("VAEDecodeAudio", { samples: o(out), vae: o(avae) }));
  const video = g.add("CreateVideo", { images: o(up ?? smooth ?? framesNode), fps: smooth ? 48 : 24, audio });
  g.add("SaveVideo", { video: o(video), filename_prefix: p.prefix, format: "auto", "format.codec": "auto" }, "result");
  return g.graph;
}

/** Official Viggle Image Swap prompt matching Viggle/Viggle-Image-Swap inference/swap.py (image 1 = sheet, image 2 = source frame). */
export function viggleImageSwapPrompt(o: { who?: string; where?: string; kept?: number } = {}): string {
  const who = (o.who ?? "").trim().replace(/^(the|a|an)\s+/i, "") || "person";
  const where = (o.where ?? "").trim();
  const kept = Math.max(0, Math.round(o.kept ?? 0));
  const keepTail = kept === 1 ? ", and leave the other person unchanged." : kept > 1 ? ", and leave the other people unchanged." : ".";
  return (
    `Replace the ${who}${where ? ` ${where}` : ""} in image 2 with the character from image 1. ` +
    `Keep everything else exactly as in image 2: the pose, expression, framing, background and lighting${keepTail}`
  );
}

export interface Qwen21ViggleSwapOpts {
  /** 1536x1024 4-panel character sheet (left third portrait, right two thirds front/side/back full body) */
  sheet: string;
  /** Source frame to repaint (e.g. Frame 0 of guide video) */
  scene: string;
  /** Output width/height matching the scene aspect ratio at ~1 MP (multiples of 32) */
  width: number;
  height: number;
  prompt?: string;
  who?: string;
  where?: string;
  kept?: number;
  seed: number;
  strength?: number;
  /** Use QwenImage21Cache (lossless KV cache for references when node is present) */
  kvCache?: boolean;
  prefix: string;
}

/** Stage 1 Keyframe Swap via Qwen-Image-2.1 + Viggle Image Swap v0.1 LoRA (unmerged runtime branch via ViggleTurboLora,
 *  6 steps without CFG, resolution-shifted ViggleTurboSigmas). Keeps image_1=sheet, image_2=scene to match training order
 *  while overriding output dimensions via EmptyLatentImage so 9:16 vertical scenes keep their exact aspect ratio. */
export function buildQwen21ViggleSwap(p: Qwen21ViggleSwapOpts): ApiGraph {
  const g = new G();
  const unet = g.add("UNETLoader", { unet_name: M.qwen21, weight_dtype: "default" });
  let model: Link = o(g.add("ViggleTurboLora", { model: o(unet), lora_name: M.qwen21ViggleSwap, strength: p.strength ?? 1 }, "Viggle Image Swap LoRA (unmerged)"));
  if (p.kvCache) model = o(g.add("QwenImage21Cache", { model, device: "auto", dtype: "default" }, "Qwen 2.1 KV cache"));
  const clip = g.add("CLIPLoader", { clip_name: M.qwen21TE, type: "qwen_image", device: "default" });
  const vae = g.add("VAELoader", { vae_name: M.qwen21Vae });

  const sheetRaw = g.add("LoadImage", { image: p.sheet }, "Character sheet (image 1)");
  const sceneRaw = g.add("LoadImage", { image: p.scene }, "Source frame (image 2)");
  const sheet = g.add("ImageScaleToTotalPixels", { image: o(sheetRaw), upscale_method: "lanczos", megapixels: 1.0, resolution_steps: 16 });
  const scene = g.add("ImageScaleToTotalPixels", { image: o(sceneRaw), upscale_method: "lanczos", megapixels: 1.0, resolution_steps: 16 });

  const prompt = (p.prompt ?? "").trim() || viggleImageSwapPrompt({ who: p.who, where: p.where, kept: p.kept });
  const enc = g.add("TextEncodeQwenImage21", {
    clip: o(clip), vae: o(vae), prompt, negative_prompt: "", resolution: 1024,
    "images.image_1": o(sheet), "images.image_2": o(scene),
  });
  const empty = g.add("EmptyLatentImage", { width: p.width, height: p.height, batch_size: 1 });
  const sigmas = g.add("ViggleTurboSigmas", { latent: o(empty), nodes: "1.0, 0.9375, 0.875, 0.75, 0.5, 0.25" });
  const noise = g.add("RandomNoise", { noise_seed: p.seed });
  const guider = g.add("BasicGuider", { model, conditioning: o(enc, 0) });
  const sampler = g.add("KSamplerSelect", { sampler_name: "euler" });
  const out = g.add("SamplerCustomAdvanced", { noise: o(noise), guider: o(guider), sampler: o(sampler), sigmas: o(sigmas), latent_image: o(empty) });
  const dec = g.add("VAEDecode", { samples: o(out), vae: o(vae) });
  g.add("SaveImage", { images: o(dec), filename_prefix: p.prefix }, "result");
  return g.graph;
}

/** Official 6-section MiniMax-H3 Viggle Remake structured target-video prompt (Viggle/Viggle-Remake PROMPTING.md).
 *  Describes the desired target video affirmatively (never edit commands or negative ban lists). */
export function viggleRemakeSwapPrompt(o: {
  details?: string;
  who?: string;
  notes?: string;
  pictures?: number;
  seconds?: number;
  soundscape?: string;
}): string {
  const n = Math.max(1, Math.min(4, o.pictures ?? 1));
  const picRefs = Array.from({ length: n }, (_, i) => `<Picture ${i + 1}>`);
  const picList = n === 1 ? picRefs[0] : `${picRefs.slice(0, -1).join(", ")} and ${picRefs[n - 1]}`;
  const details = (o.details ?? "").trim().replace(/\.+$/, "") || "adult woman shown in <Picture 1>";
  const who = (o.who ?? "").trim();
  const whoLabel = who && !/^person$/i.test(who) ? `the ${who}` : "the main subject";
  const secs = Math.max(3.75, Math.min(14.4, o.seconds ?? 5.2));
  const endTs = `00:${secs.toFixed(3).padStart(6, "0")}`;
  const notes = (o.notes ?? "").trim();
  const noteSentence = notes ? ` ${notes.replace(/([^.!?])$/, "$1.")}` : "";
  const sound = (o.soundscape ?? "").trim() || "Natural room ambience and subtle fabric movement matching <Video 1>.";
  return [
    "subject_definitions:",
    `<Video 1> is the source video providing the continuous ${secs.toFixed(1)} second take, camera motion, framing, lighting, environment, and complete physical performance.`,
    `<Subject 1> is the ${details} shown in ${picList}, defining the exact face, hair, skin texture, body proportions, and clothing of the subject in the target video.`,
    "",
    "summary:",
    `A continuous ${secs.toFixed(1)} second live-action video where <Subject 1> from ${picList} replaces ${whoLabel} from <Video 1>, matching every body movement, hand gesture, head turn, gaze shift, and facial expression while preserving the exact environment, lighting, colors, and camera motion of <Video 1>.`,
    "",
    "retention_analysis:",
    "Keep the entire background, room geometry, props, shadows, color grade, camera path, framing, timing, and audio of <Video 1> unchanged. Keep <Subject 1>'s exact facial structure, eyes, hair, skin tone, body silhouette, and outfit from " + picList + " completely consistent from start to finish.",
    "",
    "detailed_description:",
    `[Shot 1] 00:00.000 - ${endTs}: <Subject 1> appears in the exact position and framing of ${whoLabel} in <Video 1>, performing the identical motion, posture shifts, arm and hand gestures, head angle, eye contact, and facial expressions frame by frame with natural skin detail, realistic hair physics, and steady fabric folds under the scene's lighting.${noteSentence}`,
    "",
    "overall_soundscape:",
    sound,
    "",
    "non_diegetic_music:",
    "N/A",
  ].join("\n");
}

export interface ViggleRemakeSwapOpts {
  video: string;
  start: number;
  end: number;
  hasAudio?: boolean;
  useAudio?: boolean;
  /** 1 to 4 painted keyframes (ref_1..ref_4). Usually Frame 0 repainted by Stage 1. */
  pictures: string[];
  /** Comma-separated frame indices matching pictures (e.g. "0" or "0, 96"), or "" for refs-only without keyframe pinning */
  pins?: string;
  /** 480 (832x480 / 480x832 fast) or 736 (1280x736 / 736x1280 hero) */
  shortEdge?: 480 | 736;
  /** Sigma where pinned keyframes release (default 0.9 = pinned for 4 of 6 steps, free for last 2) */
  keyframeUntil?: number;
  prompt: string;
  seed: number;
  /** Extra optional H3 LoRAs (e.g. MysticXXX_MMH3-V4 for explicit clips) */
  loras?: LoraPick[];
  /** Append FlashVSR+ Turbo 2x diffusion video upscaler (turns 480p into crisp 2K with wavelet color-fix) */
  flashvsr2x?: boolean;
  /** Portrait source video (e.g. 9:16 vertical) so FlashVSR+ preserves vertical framing */
  portrait?: boolean;
  lowMemDecode?: boolean;
  kitchen?: boolean;
  plain?: boolean;
  prefix: string;
}

/** Viggle Remake 20B Video Swap (pre-merged INT8 convrot + ComfyUI-Viggle-Remake custom nodes):
 *  6-step official schedule (ManualSigmas), RemakeConditioning (video + 1..4 refs + optional frame pins),
 *  RemakeKeyframeUntil(0.9), RemakeNoise, full FP16 video VAE, optional FlashVSR+ Turbo 2x, and comfy kitchen attention on RTX 5090. */
export function buildViggleRemakeSwap(p: ViggleRemakeSwapOpts): ApiGraph {
  const g = new G();
  const unet = g.add("UNETLoader", { unet_name: M.h3ViggleSwap, weight_dtype: "default" }, "Viggle Remake 20B Swap (INT8)");
  let model: Link = o(unet);
  if (p.kitchen === true) model = o(g.add("ModelAttentionBackend", { model, attention: "comfy kitchen attention" }, "Faster attention (kitchen)"));
  else if (p.kitchen !== false) model = fastAttn(g, model);
  const extraLoras = activeLoras(p.loras ?? []).filter((l) => !/character_swap|dmd_ref2va_8step|ref2v_turbo|fl2v_turbo|viggle_remake/i.test(l.name));
  for (const l of extraLoras) model = o(g.add("LoraLoaderModelOnly", { model, lora_name: l.name, strength_model: l.strength }));
  model = o(g.add("RemakeKeyframeUntil", { model, keyframe_until: p.keyframeUntil ?? 0.9 }, "Release keyframes < 0.9"));

  const clip = g.add("CLIPLoader", { clip_name: M.h3TE, type: "minimax", device: "default" });
  const vvae = g.add("VAELoader", { vae_name: M.h3VaeFp16 });
  const avae = g.add("VAELoader", { vae_name: M.h3AudioVae });

  const span = Math.max(3.75, Math.min(14.375, (p.end || 5.2) - (p.start || 0)));
  const frames = viggleFramesFloor(span);
  const shortEdge = p.shortEdge === 736 ? 736 : 480;

  const vid = g.add("VHS_LoadVideo", {
    video: p.video, force_rate: 24, custom_width: 0, custom_height: 0,
    frame_load_cap: frames, skip_first_frames: Math.max(0, Math.round((p.start || 0) * 24)),
    select_every_nth: 1, format: "None",
  }, "Source video (24 fps)");

  const pics = p.pictures.slice(0, 4);
  const refInputs: Inputs = {};
  pics.forEach((f, i) => {
    refInputs[`ref_${i + 1}`] = o(g.add("LoadImage", { image: f }, `Keyframe ref ${i + 1}`));
  });

  // RemakeConditioning asserts len(pins) in (0, len(refs)) and -1 <= pin < frames (our -1 patch = unpinned identity ref).
  // Trailing refs past explicit pins default to -1 so <Picture 2..4> reinforce identity without overwriting Frame 0!
  const rawPins = (p.pins ?? "")
    .replace(/,/g, " ")
    .trim()
    .split(/\s+/)
    .filter(Boolean)
    .map((x) => {
      const n = Math.round(Number(x));
      if (!Number.isFinite(n)) return 0;
      return n < 0 ? -1 : Math.min(frames - 1, n);
    });
  const cleanPins = rawPins.length === 0
    ? ""
    : rawPins.slice(0, pics.length).concat(Array(Math.max(0, pics.length - rawPins.length)).fill(-1)).join(", ");

  const keepAudio = !!p.hasAudio && p.useAudio !== false;
  const prompt = (p.prompt ?? "").trim() || viggleRemakeSwapPrompt({ pictures: pics.length, seconds: frames / 24 });
  const cond = g.add("RemakeConditioning", {
    clip: o(clip), vae: o(vvae), audio_vae: o(avae), source: o(vid, 0),
    ...(keepAudio ? { audio: o(vid, 2) } : {}),
    prompt, ...refInputs, pins: cleanPins, frames, short_edge: shortEdge,
  }, "Viggle Remake conditioning");

  const noise = g.add("RemakeNoise", { positive: o(cond, 0), seed: p.seed });
  const guider = g.add("BasicGuider", { model, conditioning: o(cond, 0) });
  const sampler = g.add("KSamplerSelect", { sampler_name: "euler" });
  const sigmas = g.add("ManualSigmas", { sigmas: "1.0, 0.990476, 0.965243, 0.923077, 0.8, 0.631579, 0.0" }, "Viggle 6-step sigmas");
  const out = g.add("SamplerCustomAdvanced", { noise: o(noise), guider: o(guider), sampler: o(sampler), sigmas: o(sigmas), latent_image: o(cond, 1) });

  const dec = p.lowMemDecode
    ? g.add("VAEDecodeTiled", { samples: o(out), vae: o(vvae), tile_size: 512, overlap: 64, temporal_size: 64, temporal_overlap: 8 })
    : g.add("VAEDecode", { samples: o(out), vae: o(vvae) });

  const longEdge = Math.floor((shortEdge * 16) / 9 / 32) * 32;
  let framesNode = dec;
  if (p.flashvsr2x && !p.plain) {
    const baseW = p.portrait ? shortEdge : longEdge;
    const baseH = p.portrait ? longEdge : shortEdge;
    const fsz = flashvsrSize(baseW, baseH);
    const fm = g.add("FlashVSR_SM_Model", {
      dit: M.flashvsrDit, lq_proj: M.flashvsrLqProj, prompt_embed: M.flashvsrPrompt, version: "plus_turbo",
    }, "FlashVSR+ Turbo Model");
    const fs = g.add("FlashVSR_SM_Sampler", {
      model: o(fm), image: o(dec), width: fsz.width, height: fsz.height,
      seed: Math.abs(Math.floor(p.seed)) % 2147483647, scale: 2,
      kv_ratio: 3.5, local_range: 11, sparse_ratio: 2.0, offload: true, chunk_q: 0, long_mode: false,
    }, "FlashVSR+ Turbo 2x");
    const fv = g.add("FlashVSR_SM_Vae", { vae: "none", tcd_encoder: M.flashvsrTcd }, "FlashVSR+ TCDecoder");
    framesNode = g.add("FlashVSR_SM_Decoder", {
      latent: o(fs), vae: o(fv), tiled: true, tile_size: 64, overlap: 16,
      temporal_size: 64, temporal_overlap: 8, color_fix: true, fix_method: "wavelet",
    }, "FlashVSR+ Wavelet Decode");
  }

  const it = interpOn();
  const smooth = it.on && !p.plain ? g.add("FrameInterpolate", { interp_model: o(g.add("FrameInterpolationModelLoader", { model_name: M.rife })), images: o(framesNode), [it.widget]: 2 }) : null;
  const upBy = Math.round(Math.min(4, 1920 / Math.max(shortEdge, longEdge)) * 100) / 100;
  const up = !p.flashvsr2x && rtxOn() && upBy >= 1.1 && !p.plain ? g.add("RTXVideoSuperResolution", {
    images: o(smooth ?? framesNode), resize_type: "scale by multiplier", "resize_type.scale": upBy,
    quality: "HIGHBITRATE_ULTRA", strength: 1, image_encoding: "8-bit RGB",
  }) : null;
  const audio: Link = keepAudio ? o(vid, 2) : o(g.add("VAEDecodeAudio", { samples: o(out), vae: o(avae) }));
  const video = g.add("CreateVideo", { images: o(up ?? smooth ?? framesNode), fps: smooth ? 48 : 24, audio });
  g.add("SaveVideo", { video: o(video), filename_prefix: p.prefix, format: "auto", "format.codec": "auto" }, "result");
  return g.graph;
}

export interface PromptRefVideo { file: string; tag: string; label: string; start: number; end: number; useSound: boolean }
export interface PromptRefAudio { tag: string; label: string }
export interface PromptOpts {
  pictures: PromptRefPicture[];
  videos: PromptRefVideo[];
  audios: PromptRefAudio[];
  idea: string;
  seconds: number;
  cuts: number; // 0 = let it decide
  camera: string;
  mode: string;
  guide: string; // the writer's instructions — "" when they come from the prompt file (system prompt)
  seed: number;
  /** the "Plan a video writer" prompt file (same one in every tab) and which model runs it */
  writer?: { file: string; params: StageParams; thinking?: "auto" | "on" | "off"; big?: boolean };
  /** saved characters among the pictures: their name, look line and the <Picture n> tags of their views */
  characters?: { name: string; look: string; tags: string[] }[];
  /** music: "score" (default) = a non-diegetic background score, "scene" = only sounds in the scene, "none" */
  music?: "score" | "scene" | "none";
  /** mouths closed and still (default) — or "talk" */
  mouth?: "closed" | "talk";
}

/** the writer's music instruction for each choice */
export function musicLine(music: "score" | "scene" | "none" | undefined, ownSound: boolean, mouth?: "closed" | "talk"): string {
  const m = music ?? "score";
  if (m === "none") return `Music: none at all — only the sounds of the scene (${mouth === "talk" ? "voices, " : ""}footsteps, cloth, ambience).`;
  if (m === "scene") return "Music: only music that is actually playing inside the scene, if any (a radio, a band, a phone). No background score.";
  return ownSound
    ? "Music: if the reference sound isn't music, add a non-diegetic score under it (see below); if it is, it's the soundtrack — don't add another."
      + " A non-diegetic score is background music only the viewer hears — nothing in the scene plays it."
    : "Music: add a non-diegetic score — background music only the viewer hears; nothing in the scene plays it (no speakers, instruments or radios on screen)."
      + " Write ONE SOUND line for it covering the whole video: genre, instruments, tempo and mood, and how it builds, drops or swells with the action and cuts."
      + (mouth === "talk" ? " Keep the scene's own sounds (footsteps, cloth, voices, ambience) on their own SOUND lines, softer under the music, and keep speech clear above it."
        : " Keep the scene's own sounds (footsteps, cloth, breathing, ambience) on their own SOUND lines, softer under the music.");
}

/** Animate without planning: a prompt that says nothing about music gets the score line (a plan already has its SOUND lines) */
export function withMusic(prompt: string, music: "score" | "scene" | "none" | undefined): string {
  const m = music ?? "score";
  if (!prompt.trim() || /\b(music|score|soundtrack|song|melody|beat|SOUND \|)/i.test(prompt)) return prompt;
  if (m === "none") return `${prompt.trimEnd()}\n\nNo music: only the sounds of the scene.`;
  if (m === "scene") return prompt;
  return `${prompt.trimEnd()}\n\nNon-diegetic background music (a score only the viewer hears) fitting the mood, under the scene's own sounds.`;
}

export const DEFAULT_GUIDE = `You plan short videos for the MiniMax H3 video model. You turn the user's idea into a precise, richly detailed timeline. H3 follows long, concrete descriptions far better than short phrases, so write a lot — never a few words where a full paragraph fits.

Rules:
- Refer to every person, place and thing that has a reference ONLY by its tag, exactly as written, e.g. <Picture 1>. Never invent tags.
- Everyone in the video is an adult. Never describe anyone as a child or as young-looking.
- Cuts must cover the whole video from 0:00 to the end with no gaps or overlaps. If the user asks for one cut, write exactly one cut.
- Image → video: the video starts exactly on <Picture 1>. Describe what changes from that first frame, and say that everything else (face, hair, outfit, place, light, colours, art style, framing) stays exactly as in <Picture 1>.

How much to write:
- Each cut's "what happens" is ONE long paragraph on one line: about 25 words per second of the cut, at least 80 words (a 10-second single cut ≈ 200–280 words).
- Go beat by beat with times inside the paragraph ("0:00–0:02 …, 0:02–0:05 …"), so every second is covered.
- Name the body parts and how they move: head tilt, eyes and gaze, eyebrows, mouth, shoulders, each arm, each hand and its fingers, hips, legs, weight shifts, breathing. Say the speed (slowly, a quick flick), the direction and where each movement ends.
- Describe secondary motion: hair, clothes, fabric, jewellery, anything held, reflections, dust, steam, background people or objects.
- Describe the camera in detail: framing, height, angle, lens feel, how it moves (handheld sway and micro-shake, slow push-in, drift, focus pulls), and whether it ever stops.
- Describe light and colour and how they change, and the surface feel (skin texture, film grain, paint, gloss).
- Repeat each character's key look (hair, eyes, outfit) inside every cut they appear in.

Output ONLY lines in these formats, nothing else (no titles, no explanations, no markdown):
STYLE | the look of the whole clip in 40–80 words: medium (photo, film, anime, painting), lens and camera feel, lighting, colour palette, texture, mood
CUT | start | end | shot and camera | what happens (the long paragraph)
SAY | time | who (a tag) | voice (an audio tag or "none") | the exact words
SOUND | start | end | what is heard
Times look like 0:00, 0:06 or 0:06.5.
Spoken lines go on SAY lines with the exact words in plain text. Sound goes on SOUND lines: music, voices, effects, ambience, with when they start and stop. If a reference video is given, say in the cut which part copies it (dance moves, motion, camera move).`;

export function fmtTime(s: number): string {
  const m = Math.floor(s / 60);
  const r = s - m * 60;
  const whole = Number.isInteger(Math.round(r * 10) / 10) ? String(Math.round(r)).padStart(2, "0") : (Math.round(r * 10) / 10).toFixed(1).padStart(4, "0");
  return `${m}:${whole}`;
}

/** what the describer answers when someone in a clip might be under 18; the Studio stops there */
export const MINOR_FLAG = "UNDERAGE_STOP";

/** evenly spaced frames from the trimmed part of a clip: [VHS_LoadVideo node, frame count, seconds between frames] */
function clipFrames(g: G, v: { file: string; start: number; end: number }): [string, number, number] {
  const len = Math.max(0.5, v.end - v.start);
  const n = Math.max(4, Math.min(10, Math.round(len * 1.2)));
  const nth = Math.max(1, Math.floor((len * 24) / n));
  const vid = g.add("VHS_LoadVideo", {
    video: v.file, force_rate: 24, custom_width: 0, custom_height: 384,
    frame_load_cap: n, skip_first_frames: Math.round(v.start * 24), select_every_nth: nth, format: "None",
  });
  return [vid, n, nth / 24];
}

/** the local writer model (Fable 9B + its vision projector) looks at the frames of one clip and says what happens */
function describeClip(g: G, v: { file: string; start: number; end: number }, seed: number, detail: "motion" | "full"): string {
  const [vid, n, step] = clipFrames(g, v);
  const last = fmtTime((n - 1) * step);
  const prompt = [
    `These ${n} pictures are frames from ONE video clip, in order, one every ${step.toFixed(2)} s (frame 1 is 0:00, frame ${n} is ${last}).`,
    "Describe what happens in the clip in time order with rough timestamps (0:00, 0:01.5 ...): the action, every movement or dance move and how the body moves, gestures, how the camera moves and the framing (wide, medium, close-up), and when anything changes.",
    detail === "motion"
      ? "Call the people 'person A', 'person B'. Do NOT describe their faces, hair, bodies or clothes — only what they do. Mention the setting in a few words."
      : "Then, in one or two sentences, describe the people (hair, clothes, build — no names), the setting and the lighting.",
    "Everyone must be an adult. If anyone in the frames could be under 18, answer with only the word " + MINOR_FLAG + ".",
    "Write plain sentences, no lists, no headings, no more than 160 words.",
  ].join("\n");
  return g.add("LLMTextProcessor", {
    model: M.llmWriter, mmproj: M.llmWriterVision, system_prompt: "none", prompt,
    max_tokens: 500, temperature: 0.3, top_p: 0.8, top_k: 20, repeat_penalty: 1.05, ctx_size: 16384,
    memory_mode: "auto", n_gpu_layers: 99, n_cpu_moe_layers: 1, seed: seed % 2 ** 31, timeout_seconds: 300, reasoning: "off", image: o(vid, 0),
  });
}

/** "Read the clip for me": one clip → a plain description of what happens in it */
/** one part of a long video: what happens, how long, and its own fixed seed (so a rerun finds it in H3 Relay's cache) */
export interface LongShot { prompt: string; seconds: number; seed: number }
/** Long video (past H3's 15 s): H3 Relay's native continuation — Sequence Start → Generate Shot → Generate Shot …. Each part
 *  after the first starts from the last `overlap` frames of the one before (picture AND sound, inside the model), so motion,
 *  light and audio carry across the join; those frames are trimmed when the parts are joined. Her pictures (up to 9) go into
 *  every part. Parts are cached on disk by Relay: a graph with parts 1…k runs only the ones not made yet, so a crash or a
 *  rerun picks up where it stopped. `upTo` = the last part this job makes; `assemble` joins them all (the last job). */
export function buildLong(p: { run: string; global: string; shots: LongShot[]; upTo: number; images: string[]; firstFrame?: string; lastFrame?: string;
  width: number; height: number; overlap: 18 | 35 | 52 | 69; turbo: boolean; loras: LoraPick[]; anime?: boolean; refImageSize: "match" | "max";
  kitchen: boolean; assemble: boolean; prefix: string }): ApiGraph {
  const g = new G();
  let model: Link = o(g.add("H3RelayH3ModelLoader", { model_name: M.h3Ref, weight_dtype: "default", manual_cache_revision: "v1" }));
  if (p.turbo) model = o(g.add("H3RelayModelLoRA", { model, lora_name: M.h3TurboRef, strength: 1 }, "Turbo (4 steps)"));
  for (const l of activeLoras(p.loras)) model = o(g.add("H3RelayModelLoRA", { model, lora_name: l.name, strength: l.strength }));
  const real = realismOn() && !p.anime;
  if (real) model = o(g.add("H3RelayModelLoRA", { model, lora_name: M.h3Realism, strength: 0.8 }, "Realistic skin"));
  if (p.kitchen) model = o(g.add("H3RelayAttention", { model, attention: "comfy kitchen attention" }));
  // turbo: its 4 steps on euler/simple; full: Relay's own default (euler + its beta57 curve + Spectrum, 16 steps)
  let seq: Link = o(g.add("H3RelaySequenceStart", { run_name: p.run, global_prompt: real ? `${REALISM_TRIGGER} ${p.global}`.trim() : p.global, width: p.width, height: p.height,
    h3_overlap_frames: p.overlap, sampler: "euler", scheduler: p.turbo ? "simple" : "beta57", spectrum_enabled: !p.turbo }));
  const pics = p.images.slice(0, 9).map((f) => o(g.add("LoadImage", { image: f })));
  const refs: Inputs = {};
  pics.forEach((l, i) => { refs[i < 3 ? `reference_image_${i + 1}` : `additional_reference_images.reference_image_${i + 1}`] = l; });
  const first = p.firstFrame ? o(g.add("LoadImage", { image: p.firstFrame })) : null;
  const lastIdx = Math.min(p.upTo, p.shots.length - 1);
  for (let i = 0; i <= lastIdx; i++) {
    const s = p.shots[i];
    const lastOfAll = i === p.shots.length - 1;
    const end = lastOfAll && p.lastFrame ? o(g.add("LoadImage", { image: p.lastFrame })) : null;
    seq = o(g.add("H3RelayGenerateShot", { h3_model: model, sequence: seq, prompt: s.prompt, seed: s.seed, duration_seconds: Math.max(1, Math.min(15, s.seconds)),
      h3_steps: p.turbo ? 4 : 16, output_crf: 18, ref_image_size: p.refImageSize, shot_id: `part_${String(i + 1).padStart(2, "0")}`,
      ...(i === 0 && first ? { first_frame: first } : {}), ...(end ? { last_frame: end } : {}), ...refs }, `Part ${i + 1}`));
  }
  if (p.assemble) g.add("H3RelayAssembleRaw", { sequence: seq, filename: p.prefix, audio_bitrate: 256 }, "result");
  return g.graph;
}

export function buildDescribeVideo(v: { file: string; start: number; end: number }, seed: number, detail: "motion" | "full"): ApiGraph {
  const g = new G();
  g.add("PreviewAny", { source: o(describeClip(g, v, seed, detail)) }, "seen");
  return g.graph;
}

/** the idea used when the box is left empty but there's a clip to copy */
export function defaultIdea(p: Pick<PromptOpts, "videos" | "pictures" | "characters">): string {
  const vids = p.videos.map((v) => v.tag).join(" and ");
  const who = p.characters?.length ? p.characters.map((c) => `${c.name} (${c.tags.join(", ")})`).join(" and ")
    : p.pictures.length ? p.pictures.map((x) => x.tag).join(" and ") : "";
  return vids ? `Recreate what happens in ${vids} as closely as possible — the same moves, timing, framing and camera${who ? `, performed by ${who} instead of the people in the clip` : ""}.` : "";
}

export function buildPromptHelper(p: PromptOpts): ApiGraph {
  const g = new G();
  // 1) the local model watches each reference clip first (a handful of frames); its notes are spliced into the writer's prompt
  const hasPeople = p.pictures.length > 0;
  const videoDescs: [PromptRefVideo, string][] = p.videos.map((v, i) => {
    const d = describeClip(g, v, p.seed + i + 1, hasPeople ? "motion" : "full");
    g.add("PreviewAny", { source: o(d) }, `seen:${v.tag}`);
    return [v, d];
  });

  // 2) assemble the writer prompt; video descriptions are spliced in at run time
  const charTags = new Set((p.characters ?? []).flatMap((c) => c.tags));
  const refLines: string[] = [];
  p.pictures.forEach((pic, i) => refLines.push(`${pic.tag}: ${pic.label || "picture"} (attached image ${i + 1})`));
  const charLines = (p.characters ?? []).map((c) =>
    `${c.name} is the person in ${c.tags.join(" and ")} (the same person in each). ${c.name}'s look: ${c.look}. In EVERY cut where ${c.name} appears, write "${c.name} (${c.tags.join(", ")})" and restate that look, so ${c.name} stays exactly the same person from start to end.`);
  const head = [
    ...(p.guide.trim() ? [p.guide, ""] : []),
    "References:",
    ...refLines,
    ...(charLines.length ? ["", "Characters:", ...charLines] : []),
    ...(p.pictures.some((x) => !charTags.has(x.tag)) ? ["", "Identity: whenever a person from the reference pictures appears, name them by their tag (e.g. <Picture 1>) in EVERY cut and restate their key look (hair, eyes, outfit) in that cut, so they stay exactly the same person from start to end."] : []),
    ...(p.videos.length && hasPeople ? ["", "The people in the reference clips are only there to show the motion: never copy their looks — the people from the reference pictures perform it."] : []),
  ].join("\n");
  let text: unknown = head;
  for (const [v, d] of videoDescs) {
    const a = g.add("StringConcatenate", { string_a: text, string_b: `${v.tag}: ${v.label || "video clip"}${v.useSound ? " (its sound is used too)" : ""}. What happens in it: `, delimiter: "\n" });
    text = o(g.add("StringConcatenate", { string_a: o(a), string_b: o(d), delimiter: "" }));
  }
  const tail = [
    ...p.audios.map((a) => `${a.tag}: ${a.label || "audio"}`),
    "",
    `Video type: ${p.mode}. Length: ${fmtTime(p.seconds)} (${p.seconds} seconds).`,
    p.cuts > 0 ? `Use exactly ${p.cuts} cut${p.cuts > 1 ? "s" : ""}.` : "Choose how many cuts fit the idea.",
    p.camera && p.camera !== "auto" ? `Camera: ${p.camera}.` : "",
    musicLine(p.music, p.audios.length > 0 || p.videos.some((v) => v.useSound), p.mouth),
    p.mouth === "talk" ? "" : MOUTH_PLAN,
    "",
    `The idea: ${p.idea.trim() || defaultIdea(p)}`,
  ].filter((l) => l !== undefined).join("\n");
  text = typeof text === "string" ? `${text}\n${tail}` : o(g.add("StringConcatenate", { string_a: text, string_b: tail, delimiter: "\n" }));

  // 3) the writer sees the pictures directly (vision projector) when there are any
  let image: Link | undefined;
  if (p.pictures.length) {
    const loads = p.pictures.map((pic) => g.add("LoadImage", { image: pic.file }));
    image = loads.length === 1 ? o(loads[0]) : o(g.add("BatchImagesNode", Object.fromEntries(loads.map((id, i) => [`images.image${i}`, o(id)]))));
  }
  const wr = p.writer;
  const big = !!wr?.big;
  const pr = wr?.params;
  const w = g.add("LLMTextProcessor", {
    model: big ? M.llmBig : M.llmWriter, mmproj: image ? (big ? M.llmBigVision : M.llmWriterVision) : "none", system_prompt: wr?.file || "none", prompt: text,
    max_tokens: Math.max(256, Math.min(16384, Math.round(pr?.max_tokens ?? 3000))), temperature: pr?.temperature ?? 0.7, top_p: pr?.top_p ?? 0.8,
    top_k: Math.max(1, Math.round(pr?.top_k ?? 20)), repeat_penalty: pr?.repeat_penalty ?? 1.05, ctx_size: 16384,
    memory_mode: "auto", n_gpu_layers: 99, n_cpu_moe_layers: 1, seed: p.seed % 2 ** 31, timeout_seconds: big ? 900 : 300,
    reasoning: wr?.thinking ?? "off", ...(image ? { image } : {}),
  });
  g.add("PreviewAny", { source: o(w, 0) }, "timeline");
  return g.graph;
}

// ---------------------------------------------------------------- Scenes pipeline: one LLM stage with a dropped-in system prompt
export interface StageParams { temperature: number; top_p: number; top_k: number; repeat_penalty: number; max_tokens: number }
/** run one pipeline stage: `promptFile` is the system prompt (a file in models/LLM/prompts, passed to llama.cpp with -sysf) */
export function buildStage(p: { promptFile: string; promptChars?: number; input: string; params: StageParams; images?: string[]; big: boolean; seed: number; thinking?: "auto" | "on" | "off"; timeout?: number }): ApiGraph {
  const g = new G();
  let image: Link | undefined;
  const imgs = (p.images ?? []).filter(Boolean).slice(0, 4);
  if (imgs.length) {
    const loads = imgs.map((f) => g.add("LoadImage", { image: f }));
    image = loads.length === 1 ? o(loads[0]) : o(g.add("BatchImagesNode", Object.fromEntries(loads.map((id, i) => [`images.image${i}`, o(id)]))));
  }
  const maxTokens = Math.max(64, Math.min(16384, Math.round(p.params.max_tokens || 8192)));
  // room for the (sometimes very long) system prompt + your input + the answer (+ thinking) + pictures
  const need = ((p.promptChars ?? 8000) + p.input.length) / 3.2 + maxTokens + 1024 + imgs.length * 1200;
  const ctx = Math.min(65536, Math.max(8192, Math.ceil(need / 4096) * 4096));
  const w = g.add("LLMTextProcessor", {
    model: p.big ? M.llmBig : M.llmWriter, mmproj: image ? (p.big ? M.llmBigVision : M.llmWriterVision) : "none",
    system_prompt: p.promptFile, prompt: p.input,
    max_tokens: maxTokens, temperature: p.params.temperature ?? 0.6,
    top_p: p.params.top_p ?? 0.9, top_k: Math.max(1, Math.round(p.params.top_k ?? 40)), repeat_penalty: p.params.repeat_penalty ?? 1.05,
    ctx_size: ctx, memory_mode: "auto", n_gpu_layers: 99, n_cpu_moe_layers: 1, seed: p.seed % 2 ** 31, timeout_seconds: p.timeout ?? 1200, reasoning: p.thinking ?? "off",
    ...(image ? { image } : {}),
  });
  g.add("PreviewAny", { source: o(w, 0) }, "out");
  if (p.thinking !== "off") g.add("PreviewAny", { source: o(w, 1) }, "thinking");
  return g.graph;
}
