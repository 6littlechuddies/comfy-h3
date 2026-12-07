// Standalone 6-Arm A/B Benchmark & Quantitative Metrics client for H3 Studio.
// Talks directly to /studio-api/ab-bench* on the rental itself (zero URL copy-paste, on-demand only).
import type { FileRef } from "./api";

export interface AbArmDef {
  id: string;
  short: string;
  family: "h3_i2v" | "viggle_swap";
  badge: string;
  tagline: string;
  output_res: string;
  est_sec_5090: number;
  proj_likeness: number;
  proj_sharpness: number;
  proj_stability: number;
  proj_drift: number;
  nsfw_grade: string;
  requires_viggle?: boolean;
  requires_flashvsr?: boolean;
}

export interface AbArmResult {
  id: string;
  short: string;
  family: "h3_i2v" | "viggle_swap";
  badge: string;
  tagline: string;
  output_res: string;
  nsfw_grade: string;
  status: "waiting" | "running" | "done" | "skipped" | "error" | "cancelled";
  error?: string;
  video?: FileRef;
  zoom_strip?: FileRef;
  width?: number;
  height?: number;
  fps?: number;
  duration_s?: number;
  sec_per_clip?: number;
  speedup_vs_ultra?: number;
  clips_per_hr_1gpu?: number;
  clips_per_hr_8gpu?: number;
  cost_per_clip_spot?: number;
  cost_500_spot?: number;
  cost_3000_spot?: number;
  cost_3000_ondemand?: number;
  hours_3000_8gpu?: number;
  likeness_score?: number;
  likeness_vs_f0?: number;
  likeness_vs_cover?: number;
  end_drift?: number;
  sharpness_score?: number;
  blotch_penalty?: number;
  stability_score?: number;
  quality_score?: number;
  efficiency_index?: number;
}

export interface AbSummaryRow {
  id: string;
  short: string;
  family: "h3_i2v" | "viggle_swap";
  badge: string;
  tagline: string;
  output_res: string;
  nsfw_grade: string;
  sec_per_clip: number;
  speedup_vs_ultra: number;
  clips_per_hr_1gpu: number;
  clips_per_hr_8gpu: number;
  cost_per_clip_spot: number;
  cost_500_spot: number;
  cost_3000_spot: number;
  cost_3000_ondemand: number;
  hours_3000_8gpu: number;
  likeness_score: number;
  sharpness_score: number;
  stability_score: number;
  end_drift: number;
  quality_score: number;
  efficiency_index: number;
}

export interface AbWaveResult {
  wave_id: string;
  wave_badge: string;
  wave_name: string;
  rating: string;
  shot_id: string;
  shot_title: string;
  seed: number;
  enhanced_h3_prompt?: string;
  enhanced_h3_provider?: string;
  enhanced_viggle_prompt?: string;
  enhanced_viggle_provider?: string;
  arms: AbArmResult[];
}

export interface AbBenchRun {
  id: string;
  status: "running" | "done" | "error" | "cancelled";
  stage: string;
  stage_detail: string;
  started_at: number;
  ended_at: number | null;
  char_id: string;
  char_name: string;
  swap_char_id: string;
  swap_char_name: string;
  source_video_inp?: string;
  arm_ids: string[];
  auto_download: boolean;
  vision_enhance?: boolean;
  flashvsr_downsample_720p?: boolean;
  viggle_realism_strength?: number;
  spot_rate: number;
  ondemand_rate: number;
  seed: number;
  done_arms: number;
  total_arms: number;
  waves: AbWaveResult[];
  summary: AbSummaryRow[];
  log?: string[];
  error?: string;
}

export interface AbWaveBrief {
  id: string;
  badge: string;
  name: string;
  rating: string;
  shotCount: number;
}

export interface AbBenchEnv {
  has_h3_i2v?: boolean;
  has_refmod?: boolean;
  has_easycache?: boolean;
  has_fast_attn?: boolean;
  has_mmaudio?: boolean;
  has_flashvsr?: boolean;
  has_viggle?: boolean;
  models: {
    fl2va?: boolean;
    vae_fp16?: boolean;
    realism_lora?: boolean;
    mmaudio_nsfw?: boolean;
    flashvsr_turbo?: boolean;
    viggle_swap?: boolean;
    qwen21?: boolean;
    h3_wave_loras_installed?: number;
    h3_wave_loras_total?: number;
    h3_wave_loras_ready?: boolean;
    vision_writer_deepseek?: boolean;
    vision_writer_openrouter?: boolean;
    vision_writer_local?: boolean;
    vision_writer_mode?: "deepseek" | "openrouter" | "local" | "none";
    vision_writer_ready?: boolean;
  };
}

export interface AbBenchInfoResponse {
  arms: AbArmDef[];
  projected_summary: AbSummaryRow[];
  waves: AbWaveBrief[];
  env: AbBenchEnv;
  runs: AbBenchRun[];
  active_id: string | null;
}

async function abApiJson<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, init);
  const txt = await r.text();
  let data: unknown = null;
  try {
    data = txt ? JSON.parse(txt) : null;
  } catch {
    data = null;
  }
  if (!r.ok) {
    throw new Error((data as { error?: string } | null)?.error || txt || `HTTP ${r.status}`);
  }
  return data as T;
}

export const fetchAbBenchInfo = () => abApiJson<AbBenchInfoResponse>("/studio-api/ab-bench");

export const startAbBench = (payload: {
  char_id: string;
  swap_char_id?: string;
  wave_ids: string[];
  arm_ids: string[];
  source_video_inp?: string;
  auto_download: boolean;
  vision_enhance?: boolean;
  flashvsr_downsample_720p?: boolean;
  viggle_realism_strength?: number;
  spot_rate: number;
  ondemand_rate: number;
  seed?: number;
}) =>
  abApiJson<AbBenchRun>("/studio-api/ab-bench/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });

export const pollAbBench = (id: string) =>
  abApiJson<AbBenchRun>(`/studio-api/ab-bench/${encodeURIComponent(id)}`);

export const cancelAbBench = (id: string) =>
  abApiJson<AbBenchRun>(`/studio-api/ab-bench/${encodeURIComponent(id)}/cancel`, { method: "POST" });

export const fetchModelGroupNow = (group: string) =>
  abApiJson<unknown>("/studio-api/downloads/later", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ group, later: false, next: true }),
  });

export const abExportUrl = (id: string) => `/studio-api/ab-bench/${encodeURIComponent(id)}/export`;
