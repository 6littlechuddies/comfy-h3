// MiniMax H3 Video Action Waves client & TypeScript models (10 Action Waves · 125 Shots · Motif & RefMod Lock).
// Talks directly to /studio-api/h3-waves* on scripts/studio_server.py.
import type { FileRef } from "./api";

export type H3WaveEngine = "pika_flex_fl2va" | "pika_flex_ref2va" | "budget_clean" | "fast_hero_fl2va" | "hero_fl2va" | "fast_eros";
export type H3PartnerSkin = "auto" | "white" | "bbc";
export type H3EnvMode = "match_anchor" | "char_world";
export type H3AudioEngine = "mmaudio_nsfw" | "mmaudio_base" | "h3_native" | "muted_hover";
export type H3VoiceMode = "nonverbal" | "foley_only" | "keep_source";
export type H3CacheMode = "auto" | "easycache" | "fbc" | "off";
export type H3Aspect = "9:16" | "3:4" | "16:9";

export interface H3RecipeLora {
  name: string;
  strength: number;
  trigger?: string;
  note?: string;
}

export interface H3WaveRecipe {
  engine: string;
  unet: string;
  videoVae: string;
  audioVae: string;
  clip: string;
  sampler: string;
  scheduler: string;
  steps: number;
  megapixels: number;
  durationSec: number;
  loras?: H3RecipeLora[];
  firstBlockCache?: {
    enabled: boolean;
    mode?: string;
    threshold?: number;
    max_consecutive_hits?: number;
    start_percent?: number;
    end_percent?: number;
  };
}

export interface H3RefModDefaults {
  enabled: boolean;
  retention: number;
  backgroundRetention: number;
  refResolution: number;
  copies: number;
  sources: string[];
  note?: string;
}

export interface H3VideoShot {
  id: string;
  slot: number;
  enabled: boolean;
  title: string;
  actionKey: string;
  setKey: string;
  setTitle: string;
  tier: string;
  rating: string;
  ftag: string;
  recommendedAnchorFtags: string[];
  durationSec: number;
  singleGirlReady: boolean;
  isMultiSubject: boolean;
  isNonEnglish: boolean;
  hasComfyWorkflow: boolean;
  workflowFile: string;
  creator: string;
  isDeooeo: boolean;
  civitaiId: number;
  civitaiPart: number;
  civitaiUrl: string;
  collectedCount: number;
  sourceBaseModel: string;
  sourceSampler: string;
  sourceSteps: number;
  sourceSize: string;
  sourceCheckpoints: string[];
  sourceLoras: { name: string; version?: string; weight?: number | null }[];
  readyPrompt: string;
  sourcePrompt: string;
  portablePrompt: string;
  recommended: boolean;
  isMultiAngle?: boolean;
  hasSpokenDialogue?: boolean;
  foreignLeakCount: number;
  musicLeakCount?: number;
  minorHitCount: number;
}

export interface H3VideoWave {
  id: string;
  actionKey: string;
  badge: string;
  name: string;
  tier: string;
  rating: string;
  summary: string;
  anchorSetKeys: string[];
  anchorFtags: string[];
  heroRecipe: H3WaveRecipe;
  fastRecipe: H3WaveRecipe;
  salivaExtraLora?: H3RecipeLora;
  shotCount: number;
  singleGirlReadyCount: number;
  deooeoCount: number;
  workflowCount: number;
  recommendedCount: number;
  isPartnered?: boolean;
  refModDefaults: H3RefModDefaults;
  shots: H3VideoShot[];
}

export interface H3WaveOptions {
  engine: H3WaveEngine;
  aspect: H3Aspect;
  megapixels: number;
  steps: number;
  max_duration_sec: number;
  use_portable: boolean;
  motif_lock: boolean;
  env_mode: H3EnvMode;
  audio_engine: H3AudioEngine;
  voice_mode: H3VoiceMode;
  saliva_foley_boost: boolean;
  multi_angle_cut: boolean;
  cache_mode: H3CacheMode;
  skip_existing: boolean;
  refmod_enabled: boolean;
  refmod_retention: number;
  refmod_copies: number;
  partner_skin: H3PartnerSkin;
  first_block_cache: boolean;
  fast_attn: boolean;
  use_realism_lora: boolean;
  use_mystic_lora: boolean;
  use_shot_loras: boolean;
  low_mem_decode: boolean;
  flashvsr_2x: boolean;
  flashvsr_downsample_720p: boolean;
  vision_enhance: boolean;
  loop_back_to_first: boolean;
  drive_backup: boolean;
}

export const DEFAULT_H3_WAVE_OPTIONS: H3WaveOptions = {
  engine: "fast_hero_fl2va",
  aspect: "9:16",
  megapixels: 0.7,
  steps: 20,
  max_duration_sec: 8,
  use_portable: true,
  motif_lock: true,
  env_mode: "match_anchor",
  audio_engine: "mmaudio_nsfw",
  voice_mode: "nonverbal",
  saliva_foley_boost: true,
  multi_angle_cut: false,
  cache_mode: "auto",
  skip_existing: true,
  refmod_enabled: true,
  refmod_retention: 0.9,
  refmod_copies: 1,
  partner_skin: "auto",
  first_block_cache: true,
  fast_attn: true,
  use_realism_lora: true,
  use_mystic_lora: true,
  use_shot_loras: true,
  low_mem_decode: false,
  flashvsr_2x: false,
  flashvsr_downsample_720p: true,
  vision_enhance: false,
  loop_back_to_first: false,
  drive_backup: true,
};

export interface H3WaveCharProgress {
  id: string;
  name: string;
  status: "waiting" | "running" | "done" | "error" | "cancelled";
  step: string;
  done_shots: number;
  total_shots: number;
  elapsed_s?: number;
  error?: string;
}

export interface H3WaveRecentOutput extends FileRef {
  char: string;
  ftag: string;
  title?: string;
  action_key: string;
  media: "video";
}

export interface H3WaveRunStatus {
  id: string;
  wave_id: string;
  wave_name: string;
  action_key: string;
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
  done_shots: number;
  total_shots: number;
  chars: H3WaveCharProgress[];
  recent_outputs: H3WaveRecentOutput[];
  log?: string[];
  log_tail?: string[];
  error?: string;
}

export interface H3WaveEnv {
  has_h3_i2v: boolean;
  has_h3_r2v?: boolean;
  has_refmod: boolean;
  has_fbc: boolean;
  has_easycache?: boolean;
  has_sigma_shift: boolean;
  has_fast_attn: boolean;
  has_mmaudio?: boolean;
  has_flashvsr?: boolean;
  models: {
    fl2va?: boolean;
    ref2va?: boolean;
    eros?: boolean;
    pika_flex_fl2va?: boolean;
    pika_flex_ref2va?: boolean;
    vae_fp16?: boolean;
    vae_int8?: boolean;
    audio_vae?: boolean;
    h3_clip?: boolean;
    realism_lora?: boolean;
    mystic_lora?: boolean;
    h3_wave_loras_installed?: number;
    h3_wave_loras_total?: number;
    h3_wave_loras_ready?: boolean;
    mmaudio_nsfw?: boolean;
    mmaudio_base?: boolean;
    flashvsr_turbo?: boolean;
    vision_writer_deepseek?: boolean;
    vision_writer_openrouter?: boolean;
    vision_writer_local?: boolean;
    vision_writer_mode?: "deepseek" | "openrouter" | "local" | "none";
    vision_writer_ready?: boolean;
  };
}

export interface H3WavesCatalogResponse {
  schemaVersion: string;
  totalWaves: number;
  totalShots: number;
  totalSingleGirlReady: number;
  totalRecommendedFlagship: number;
  motifAndFaceLock?: {
    promptTokens?: string[];
    refModEnabledByDefault?: boolean;
    zeroForeignLeakVerified?: boolean;
    zeroMusicLeakVerified?: boolean;
  };
  waves: H3VideoWave[];
  runs: H3WaveRunStatus[];
  active_id: string | null;
  gpus: number;
  env: H3WaveEnv;
}

export interface H3WavePreviewResponse {
  wave_id: string;
  shot_id: string;
  ftag: string;
  title: string;
  duration_sec: number;
  resolved_prompt: string;
  enhanced_provider?: string;
  mmaudio_prompt?: string;
  mmaudio_negative?: string;
  char_dna: {
    name: string;
    ethnicity: string;
    hair: string;
    keep_always: string;
    costume_kink: string;
    room?: string;
  };
  anchor: FileRef | null;
  anchor_source: string;
  matched_ftag: string;
  refmod_refs: (FileRef & { role?: string })[];
  refModDefaults: Partial<H3RefModDefaults>;
}

async function h3ApiJson<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, init);
  const txt = await r.text();
  let data: unknown = null;
  try {
    data = txt ? JSON.parse(txt) : null;
  } catch {
    data = null;
  }
  if (!r.ok) {
    const errMsg = (data as { error?: string } | null)?.error || txt || `HTTP ${r.status}`;
    throw new Error(errMsg);
  }
  return data as T;
}

export const fetchH3Waves = () => h3ApiJson<H3WavesCatalogResponse>("/studio-api/h3-waves");

export const previewH3Wave = (payload: {
  wave_id: string;
  shot_id?: string;
  char_id?: string;
  partner_skin?: H3PartnerSkin;
  env_mode?: H3EnvMode;
  voice_mode?: H3VoiceMode;
  saliva_foley_boost?: boolean;
  multi_angle_cut?: boolean;
  use_portable?: boolean;
  motif_lock?: boolean;
  vision_enhance?: boolean;
  max_duration_sec?: number;
  use_realism_lora?: boolean;
  global_prefix?: string;
  global_suffix?: string;
}) =>
  h3ApiJson<H3WavePreviewResponse>("/studio-api/h3-waves/preview", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });

export const startH3Wave = (payload: {
  wave_id: string;
  wave_name?: string;
  char_ids: string[];
  shot_ids?: string[];
  shots?: Partial<H3VideoShot>[];
  global_prefix?: string;
  global_suffix?: string;
  options: H3WaveOptions;
}) =>
  h3ApiJson<H3WaveRunStatus>("/studio-api/h3-waves/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });

export const pollH3Wave = (id: string) =>
  h3ApiJson<H3WaveRunStatus>(`/studio-api/h3-waves/${encodeURIComponent(id)}`);

export const pauseH3Wave = (id: string) =>
  h3ApiJson<H3WaveRunStatus>(`/studio-api/h3-waves/${encodeURIComponent(id)}/pause`, { method: "POST" });

export const resumeH3Wave = (id: string) =>
  h3ApiJson<H3WaveRunStatus>(`/studio-api/h3-waves/${encodeURIComponent(id)}/resume`, { method: "POST" });

export const cancelH3Wave = (id: string) =>
  h3ApiJson<H3WaveRunStatus>(`/studio-api/h3-waves/${encodeURIComponent(id)}/cancel`, { method: "POST" });

export const fetchMmaudioNow = () =>
  h3ApiJson<unknown>("/studio-api/downloads/later", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ group: "mmaudio", later: false, next: true }),
  });

export const fetchH3NsfwLorasNow = () =>
  h3ApiJson<unknown>("/studio-api/downloads/later", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ group: "h3_nsfw_loras", later: false, next: true }),
  });

export const fetchFlashVsrNow = () =>
  h3ApiJson<unknown>("/studio-api/downloads/later", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ group: "flashvsr", later: false, next: true }),
  });
