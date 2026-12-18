export interface User {
  id: string;
  email: string;
  username: string;
  is_active: boolean;
  created_at: string;
}

export interface AuthTokenResponse {
  access_token: string;
  token_type: string;
  user: User;
}

export type ProviderType = "mock" | "openai_compat" | "gemini" | "kling" | "fish_audio" | "custom";
export type CapabilityType = "text" | "image" | "video" | "tts" | "music";

export interface ModelCredential {
  id: string;
  name: string;
  provider: ProviderType;
  capability: CapabilityType;
  model_name: string;
  base_url: string | null;
  key_mask: string;
  is_default: boolean;
  is_active: boolean;
  unit_price_config: Record<string, unknown>;
  last_tested_at: string | null;
  last_test_status: "untested" | "ok" | "failed";
  last_test_message: string | null;
  last_test_latency_ms: number | null;
  created_at: string;
  updated_at: string;
}

export interface CredentialTestResponse {
  ok: boolean;
  status: string;
  error_code: string | null;
  message: string;
  latency_ms: number;
  credential: ModelCredential;
}

export interface BudgetPolicy {
  id: string;
  default_batch_limit_usd: string;
  daily_limit_usd: string;
  monthly_limit_usd: string;
  currency: string;
  updated_at: string;
}

export type AssetType = "character" | "scene" | "style" | "bgm" | "sfx";

export interface Asset {
  id: string;
  asset_type: AssetType;
  name: string;
  description: string;
  prompt_tags: string;
  voice_id: string | null;
  source: "user_uploaded" | "ai_generated";
  primary_storage_key: string | null;
  mime_type: string | null;
  file_size_bytes: number | null;
  sha256: string | null;
  metadata_json: Record<string, unknown>;
  reference_count: number;
  created_at: string;
  updated_at: string;
}

export type WorkflowMode = "staged" | "full_auto";
export type MotionMode = "static" | "ken_burns_2_5d" | "i2v";

export interface Series {
  id: string;
  title: string;
  synopsis: string;
  genre: string;
  visual_style_preset: string;
  default_workflow_mode: WorkflowMode;
  status: string;
  episode_count: number;
  created_at: string;
  updated_at: string;
}

export interface Episode {
  id: string;
  series_id: string;
  episode_number: number;
  title: string;
  script_content: string;
  workflow_mode: WorkflowMode;
  recap_summary: Record<string, unknown>;
  character_state_snapshot: Array<Record<string, unknown>>;
  status: string;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface ContinuityContext {
  series_id: string;
  series_title: string;
  visual_style_preset: string;
  current_episode_id: string;
  current_episode_number: number;
  previous_episode_recaps: Array<{
    episode_id: string;
    episode_number: number;
    title: string;
    recap_summary: Record<string, unknown>;
  }>;
  latest_character_states: Array<Record<string, unknown>>;
  bound_assets: Array<{
    asset_id: string;
    asset_type: string;
    name: string;
    description: string;
    voice_id: string | null;
  }>;
}

export interface DraftRevision {
  id: string;
  target_type: string;
  target_id: string;
  version_number: number;
  snapshot_json: Record<string, unknown>;
  change_summary: string;
  change_source: string;
  trace_id: string;
  created_at: string;
}

export interface Shot {
  id: string;
  episode_id: string;
  order_index: number;
  title: string;
  narration_or_dialogue: string;
  speaker_asset_id: string | null;
  emotion: string;
  visual_prompt: string;
  camera_movement: string;
  motion_mode: MotionMode;
  duration_sec: number;
  bgm_asset_id: string | null;
  selected_image_candidate_id: string | null;
  selected_video_candidate_id: string | null;
  selected_tts_candidate_id: string | null;
  is_user_edited: boolean;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface GenerationCandidate {
  id: string;
  shot_id: string | null;
  asset_id: string | null;
  media_type: "image" | "video" | "tts" | "bgm" | "sfx";
  provider: string;
  model_name: string;
  prompt_snapshot: string;
  params_json: Record<string, unknown>;
  storage_key: string | null;
  mime_type: string | null;
  file_size_bytes: number | null;
  status: "queued" | "running" | "succeeded" | "failed";
  error_code: string | null;
  error_message: string | null;
  latency_ms: number | null;
  estimated_cost_usd: string;
  trace_id: string;
  deleted_at: string | null;
  created_at: string;
}

export type BatchRunType =
  | "split_shots"
  | "gen_images"
  | "gen_videos"
  | "gen_audio"
  | "gen_bgm"
  | "render_mp4"
  | "full_auto_pipeline";

export interface AsyncTask {
  id: string;
  batch_run_id: string;
  trace_id: string;
  episode_id: string;
  shot_id: string | null;
  stage_name: string;
  stage_order: number;
  task_type: string;
  idempotency_key: string;
  status: string;
  provider: string;
  model_name: string;
  attempt_count: number;
  max_attempts: number;
  recovery_count: number;
  lease_owner: string | null;
  lease_epoch: number;
  external_job_id: string | null;
  poll_count: number;
  result_candidate_id: string | null;
  result_render_id: string | null;
  result_json: Record<string, unknown>;
  estimated_cost_usd: string;
  latency_ms: number | null;
  error_code: string | null;
  error_message: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
}

export interface BudgetPauseDetail {
  trigger_level?: "batch_limit" | "daily_limit" | "monthly_limit";
  current_spent_usd?: string;
  limit_usd?: string;
  next_task_cost_usd?: string;
  shortfall_usd?: string;
  succeeded_items?: number;
  paused_items?: number;
  message?: string;
}

export interface BatchRun {
  id: string;
  trace_id: string;
  series_id: string;
  episode_id: string;
  run_type: BatchRunType;
  workflow_mode: WorkflowMode;
  status: string;
  current_stage: string | null;
  cancel_requested: boolean;
  budget_limit_usd: string;
  budget_spent_usd: string;
  budget_extra_approved_usd: string;
  total_items: number;
  succeeded_items: number;
  failed_items: number;
  cancelled_items: number;
  pause_detail_json: BudgetPauseDetail;
  error_summary: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
  updated_at: string;
  tasks: AsyncTask[];
}

export interface RenderExport {
  id: string;
  series_id: string;
  episode_id: string;
  batch_run_id: string | null;
  trace_id: string;
  status: string;
  storage_key: string | null;
  mime_type: string;
  file_size_bytes: number | null;
  duration_sec: number | null;
  sha256: string | null;
  manifest_json: {
    shots?: Array<Record<string, unknown>>;
    bgm_asset_id?: string | null;
    subtitles_srt?: string;
  };
  error_message: string | null;
  created_at: string;
  updated_at: string;
}

export interface DiffField {
  field: string;
  before: unknown;
  after: unknown;
}

export interface DiffTargetItem {
  target_type: "shot" | "episode" | "new_shot";
  target_id: string;
  order_index?: number;
  label: string;
  base_version: number;
  is_user_edited: boolean;
  fields: DiffField[];
}

export interface ChangeProposal {
  id: string;
  thread_id: string | null;
  episode_id: string;
  trace_id: string;
  summary: string;
  target_scope: string;
  base_versions_json: Record<string, number>;
  diff_payload_json: DiffTargetItem[];
  has_user_edited_overwrite: boolean;
  status: "PENDING" | "APPLIED" | "REJECTED" | "CONFLICT";
  applied_at: string | null;
  rejected_at: string | null;
  rejection_reason: string | null;
  created_at: string;
  updated_at: string;
}

export interface ApprovalRequest {
  id: string;
  trace_id: string;
  thread_id: string | null;
  episode_id: string | null;
  action_type: string;
  risk_level: string;
  title: string;
  summary: string;
  impact_summary_json: Record<string, unknown>;
  estimated_cost_usd: string;
  action_payload_json: Record<string, unknown>;
  status: "PENDING" | "APPROVED" | "REJECTED" | "EXECUTED" | "FAILED";
  decision_note: string | null;
  decided_at: string | null;
  executed_result_json: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface AgentThread {
  id: string;
  series_id: string;
  episode_id: string;
  title: string;
  status: string;
  created_at: string;
  updated_at: string;
}

export interface AgentMessage {
  id: string;
  thread_id: string;
  trace_id: string;
  role: "user" | "assistant" | "tool" | "system";
  content: string;
  tool_name: string | null;
  tool_args_json: Record<string, unknown>;
  tool_result_json: Record<string, unknown>;
  step_index: number;
  guardrail_event: string | null;
  created_at: string;
}

export interface UsageLedgerItem {
  id: string;
  trace_id: string;
  series_id: string | null;
  episode_id: string | null;
  shot_id: string | null;
  batch_run_id: string | null;
  task_id: string | null;
  credential_id: string | null;
  trigger_source: string;
  provider: string;
  model_name: string;
  capability: string;
  input_tokens: number;
  output_tokens: number;
  media_units: string;
  latency_ms: number;
  estimated_cost_usd: string;
  status: string;
  error_code: string | null;
  created_at: string;
}

export interface UsageLedgerListResponse {
  items: UsageLedgerItem[];
  total_calls: number;
  total_estimated_cost_usd: string;
  avg_latency_ms: number;
}
